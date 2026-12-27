"""Plan first. Confirmed removals are renamed, never unlinked."""

import hashlib
import os
import secrets
import stat
from pathlib import Path

from app.config import BASE, validate_root
from app.db import connect, encode, now
from app.platform import fs
from app.platform.fs import move
from app.scanners.git_inspector import _git
from app.scanners.size_analyzer import candidate

TRASH = ".projhub-trash"


def checked_project(cfg, p):
    root = validate_root(cfg.roots[p["root_group"]])
    path = fs.assert_safe(Path(p["path"]), must_exist=True)
    if (
        not path.is_relative_to(root)
        or path.resolve(strict=True) != path
        or not path.is_dir()
        or TRASH in path.parts
        or ".git" in path.parts
        or path.name != p["name"]
        or root.stat().st_dev != path.stat().st_dev
    ):
        raise ValueError("项目超出扫描范围或含有符号链接")
    if BASE.is_relative_to(path) or path.is_relative_to(BASE) or cfg.db.is_relative_to(path):
        raise ValueError("不能操作正在运行的服务目录")
    if (
        p["lifecycle_status"] in ("ignored", "archived_external")
        or (path / ".archived_pointer.json").exists()
    ):
        raise ValueError("项目已忽略或归档")
    return path


def trash_base(cfg, p):
    root = cfg.roots[p["root_group"]]
    for target in dict.fromkeys([root, *cfg.roots.values()]):
        if (
            target.is_dir()
            and validate_root(target) == target
            and not (target / ".git").exists()
            and not fs.is_link(target / TRASH)
            and (not (target / TRASH).exists() or (target / TRASH).stat().st_dev == target.stat().st_dev)
            and not target.is_relative_to(Path(p["path"]))
            and target.stat().st_dev == root.stat().st_dev
        ):
            return target / TRASH
    raise ValueError("没有可用的同卷回收目录")


def inventory(base, relative, allow_git=False, *, nodes=None, hash_files=True):
    entries = []
    digest = hashlib.sha256()
    total = 0
    dev = base.stat().st_dev

    def walk(path):
        nonlocal total
        if fs.is_junction(path) or (fs.WIN and fs.is_link(path)):
            raise ValueError("不支持目录联接")
        info = path.lstat()
        name = path.relative_to(base).as_posix()
        digest.update(
            encode(
                [
                    name,
                    info.st_mode,
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                ]
            ).encode()
        )
        if (
            path.name in (".archived_pointer.json", TRASH)
            or (not allow_git and path.name.lower() == ".git")
            or info.st_dev != dev
        ):
            raise ValueError(f"发现仓库、归档指针或子卷，跳过 {name}")
        if stat.S_ISDIR(info.st_mode):
            for child in sorted(fs.listdir(path)):
                walk(path / child)
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            entries.append(name)
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
                if hash_files:
                    # NTFS creation time does not change after an in-place edit.
                    with fs.open_file(path, "rb") as stream:
                        digest.update(hashlib.file_digest(stream, "sha256").digest())
                    current = path.lstat()
                    if (
                        not os.path.samestat(current, info)
                        or current.st_size != info.st_size
                        or current.st_mtime_ns != info.st_mtime_ns
                    ):
                        raise ValueError("核对时文件发生变化，请重新预览")
        else:
            raise ValueError("不支持移动设备或特殊文件")

        if nodes is not None:
            nodes.append((path, info))

    for rel in relative:
        walk(base / rel)
    return dict(files=entries, bytes=total, fingerprint=digest.hexdigest())


def plan_clean(cfg, p, ids):
    path = checked_project(cfg, p)
    items = {i["id"]: i for i in p["cleanable_items"]}
    if not ids or len(ids) != len(set(ids)) or not set(ids).issubset(items):
        raise ValueError("请重新选择有效的可清理项")
    paths = []
    if (
        (path / ".git").is_symlink()
        or (path / ".git").is_file()
        or bool((path / ".git").is_dir()) != bool(p["has_git"])
    ):
        raise ValueError("仓库边界已变更或为链接工作树")
    for key in ids:
        item = items[key]
        rel = fs.relative(item["rel_path"])
        child = fs.assert_safe(path / rel, must_exist=True)
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or not rel.parts
            or child.resolve(strict=True) != child
            or ".git" in rel.parts
            or any(((path / d) / ".git").exists() for d in rel.parents if d != Path("."))
        ):
            raise ValueError("拒绝操作项目之外或其他仓库内的文件")
        kind = (
            candidate(rel.name, p["project_type"])
            if child.is_dir()
            else ("installer" if rel.suffix.lower() in {".dmg", ".exe", ".msi", ".pkg"} else None)
        )
        if kind != item["category"] or not kind:
            raise ValueError("清理项类型已变化")
        if p["has_git"] and _git(
            path, "--literal-pathspecs", "ls-files", "--cached", "-z", "--", str(rel)
        ):
            raise ValueError(f"目录含 Git 跟踪文件，禁止清理 {rel}")
        paths.append(rel.as_posix())
    summary = inventory(path, paths)
    if summary["bytes"] != sum(items[i]["bytes"] for i in ids):
        raise ValueError("文件已变化，请先重新扫描")
    return dict(
        **summary,
        items=paths,
        dest=str(trash_base(cfg, p)),
        command="移入临时回收目录，保留原相对路径。不会立即释放磁盘空间。",
    )


def create_bin(cfg, p, summary):
    target = trash_base(cfg, p)
    if str(target) != summary["dest"]:
        raise ValueError("回收位置已变化")
    fs.mkdir(target, exist_ok=True)
    if not fs.private(target):
        raise ValueError("回收目录权限不安全")
    batch = target / secrets.token_hex(12)
    fs.mkdir(batch)
    meta = dict(
        source=p["path"],
        created_at=now(),
        items=summary["items"],
        kind="archive" if "backup_path" in summary else "clean",
    )
    with fs.open_file(batch / "restore.json", "xb") as handle:
        handle.write(encode(meta).encode())
    fs.mkdir(batch / "payload")
    return batch / "payload"


def execute_clean(cfg, p, plan, log):
    path = checked_project(cfg, p)
    dest = create_bin(cfg, p, plan)
    log(f"回收位置 {dest}")
    for rel in plan["items"]:
        target = dest / rel
        fs.mkdir(target.parent, parents=True, exist_ok=True)
        move(path / rel, target)
        log(f"已移入回收目录 {rel}")
    return dict(trash=str(dest), bytes=plan["bytes"])


def plan_release(cfg, p, backup_id):
    from app.engines.backup_archive import verify_cold

    path = checked_project(cfg, p)
    record = next(
        (
            r
            for r in p["backups"]
            if r["id"] == backup_id and r["mode"] == "cold_archive" and r["verified"]
        ),
        None,
    )
    if not record:
        raise ValueError("请先完成并校验冷归档")
    if (
        path in cfg.roots.values()
        or p.get("parent_project_id")
        or any(r.is_relative_to(path) for r in cfg.roots.values())
    ):
        raise ValueError("禁止移走扫描根或嵌套项目")
    with connect(cfg.db) as c:
        if c.execute(
            "SELECT 1 FROM projects WHERE parent_project_id=? AND present=1", (p["id"],)
        ).fetchone():
            raise ValueError("含有嵌套项目，禁止整体移走")
    verify_cold(cfg, p, record)
    return dict(
        **inventory(path.parent, [path.name], True),
        items=[path.name],
        dest=str(trash_base(cfg, p)),
        backup_path=record["dest_path"],
        command="重新校验归档和源码后，将整个项目移入回收目录，在原址保留 .archived_pointer.json。",
    )


def execute_release(cfg, p, plan, log):
    path = checked_project(cfg, p)
    dest = create_bin(cfg, p, plan) / path.name
    log(f"已复核冷归档，将本地副本移入 {dest}")
    move(path, dest)
    try:
        fs.mkdir(path)
        with fs.open_file(path / ".archived_pointer.json", "xb") as f:
            f.write(
                encode(
                    dict(archive=plan["backup_path"], trash=dest, volume_uuid=cfg.uuid, created_at=now())
                ).encode()
            )
    except Exception:
        if not os.path.lexists(path):
            move(dest, path)
        raise
    with connect(cfg.db) as c:
        c.execute(
            "UPDATE projects SET present=0,lifecycle_status='archived_external' WHERE id=?", (p["id"],)
        )
    return dict(trash=str(dest), archive=plan["backup_path"])
