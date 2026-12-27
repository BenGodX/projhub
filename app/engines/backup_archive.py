"""Immutable archive versions with local seals. Every write targets a pinned volume."""

import hashlib
import json
import os
import stat
from datetime import date
from pathlib import Path

from app.db import connect, encode, now
from app.engines.cleaner import checked_project
from app.platform import fs
from app.platform.volume import volume_info
from app.scanners.git_inspector import _git
from app.scanners.size_analyzer import CATEGORIES, RELEASES

FULL = {"mirror_backup", "cold_archive"}
MODES = FULL | {"snapshot_backup", "artifacts_only"}
MANIFEST = "backup_manifest.json"
CHUNK = 1024 * 1024


def _source(cfg, p, mode):
    if cfg.mount is None:
        raise ValueError("未配置外置归档盘（可选）")
    if mode not in MODES or p["root_group"] not in cfg.roots:
        raise ValueError("备份方式或扫描分组不正确")
    source = checked_project(cfg, p)
    if cfg.mount.is_relative_to(source) or source.is_relative_to(cfg.mount):
        raise ValueError("备份源不符合白名单")
    return source


def _base(cfg, p, mode):
    prefix = cfg.archive_base
    if mode == "artifacts_only":
        prefix = prefix / "Releases" / p["name"] / date.today().isoformat()
    else:
        prefix = prefix / "Projects" / p["root_group"] / p["name"]
    if prefix.anchor or ".." in prefix.parts or any(":" in part for part in prefix.parts):
        raise ValueError("归档目录越界")
    return cfg.mount / prefix


def _identity(cfg):
    info = volume_info(cfg)
    fs.assert_safe(cfg.mount, must_exist=True)
    st = cfg.mount.stat()
    # Label-based selection must still pin the actual serial number for verification.
    key = cfg.uuid or (info or {}).get("uuid") or (info or {}).get("VolumeUUID", "")
    return key, st.st_dev, st.st_ino


def _check_mount(cfg, identity):
    if _identity(cfg) != identity:
        raise ValueError("挂载点发生变化")


def _excludes(p, mode):
    if mode in FULL:
        return []
    exclude = set(CATEGORIES) - {"dist"}
    if p.get("project_type") not in {"dotnet", "mixed"}:
        exclude -= {"bin", "obj"}
    if mode == "artifacts_only":
        exclude.add(".git")
    return sorted(exclude | {".projhub-trash"})


def _digest(path):
    with fs.open_file(path, "rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def _tree(root, exclude=(), releases=False, hash_files=False, *, legacy=False):
    """Stat seals bind a snapshot to its filesystem. Tree digests compare portable file contents."""
    fs.assert_safe(root, must_exist=True)
    seal = hashlib.sha256()
    content = hashlib.sha256()
    files = []
    dirs = []
    links = {}
    hashes = {}
    total = 0
    origin = root.stat()

    def visit(folder):
        nonlocal total
        added = False
        for name in sorted(fs.listdir(folder)):
            file = folder / name
            relative = file.relative_to(root)
            rel = relative.as_posix()
            if name == ".projhub-trash":
                if name in exclude:
                    continue
                raise ValueError("项目含临时回收站，请先处理或使用精简备份")
            st = file.lstat()
            if fs.is_junction(file) or (os.name == "nt" and fs.is_link(file)):
                raise ValueError("备份路径包含符号链接或目录联接")
            if st.st_dev != origin.st_dev:
                raise ValueError("备份目录包含其他挂载卷")
            kind = st.st_mode
            digest = ""
            if stat.S_ISDIR(kind):
                if name in exclude and ".git" not in relative.parts[:-1]:
                    continue
                matched = visit(file)
                if releases and not matched:
                    continue
                dirs.append(rel)
                size = 0
            else:
                if releases and not (
                    name.lower().endswith(RELEASES)
                    or set(relative.parts[:-1]) & {"dist", "out", "releases"}
                ):
                    continue
                if stat.S_ISLNK(kind):
                    digest = links[rel] = os.readlink(file)
                elif stat.S_ISREG(kind):
                    if hash_files:
                        digest = hashes[rel] = _digest(file)
                        after = file.lstat()
                        if (
                            not os.path.samestat(st, after)
                            or st.st_mtime_ns != after.st_mtime_ns
                            or st.st_size != after.st_size
                        ):
                            raise ValueError("校验时文件已变化")
                else:
                    raise ValueError("项目含非常规文件，请先停止相关服务")
                files.append(rel)
                size = st.st_size
                total += size
            added = True
            # Legacy manifests included POSIX permissions. New archives may live on exFAT.
            record = encode([rel, kind if legacy else stat.S_IFMT(kind), size, digest]).encode()
            content.update(record)
            seal.update(encode([rel, kind, size, st.st_ino, st.st_mtime_ns]).encode())
        return added

    seal.update(encode(origin.st_ino).encode())
    visit(root)
    return dict(
        files=files,
        dirs=dirs,
        links=links,
        hashes=hashes,
        bytes=total,
        fingerprint=seal.hexdigest(),
        sha256=content.hexdigest(),
    )


def _inventory(source, p, mode, hash_files=False, *, legacy=False):
    return _tree(source, _excludes(p, mode), mode == "artifacts_only", hash_files, legacy=legacy)


def _preview(cfg, p, mode, tree, identity):
    base = _base(cfg, p, mode)
    if not tree["files"] and not tree["dirs"]:
        raise ValueError("没有符合条件的文件")
    fs.assert_safe(base)
    # Never overwrite an earlier backup, even if its creation was interrupted.
    number = 1
    while True:
        dest = base / f"{p['id']}-{mode}-{tree['fingerprint'][:12]}-{number:04}"
        if fs.is_link(dest):
            raise ValueError("归档目标含符号链接")
        if not dest.exists():
            break
        number += 1
    return dict(
        files=tree["files"],
        bytes=tree["bytes"],
        fingerprint=tree["fingerprint"],
        volume_uuid=identity[0],
        dest=str(dest),
        command="分块复制至 files/，复用已校验的未变文件，核对条目数、逻辑字节及 SHA-256",
        excludes=_excludes(p, mode),
        mode=mode,
    )


def plan_backup(cfg, p, mode):
    source = _source(cfg, p, mode)
    identity = _identity(cfg)
    try:
        return _preview(cfg, p, mode, _inventory(source, p, mode), identity)
    except OSError as exc:
        raise ValueError("无法读取备份源或归档目录") from exc


def _inode(path):
    # Some Windows file identifiers exceed signed SQLite INTEGER.
    value = path.lstat().st_ino
    return value if value < 1 << 63 else f"id-{value:x}"


def _load_manifest(cfg, p, record, dest, key):
    fs.assert_safe(dest, must_exist=True)
    with connect(cfg.db) as c:
        seal = c.execute(
            """SELECT s.* FROM backup_seals s JOIN backup_records b ON b.id=s.backup_id
            WHERE b.id=? AND b.project_id=? AND b.verified=1 AND b.dest_path=?""",
            (record["id"], p["id"], record["dest_path"]),
        ).fetchone()
    if not seal or seal["inode"] != _inode(dest):
        raise ValueError("备份已替换或缺少本机校验记录")
    with fs.open_file(dest / MANIFEST, "rb") as fp:
        raw = fp.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != seal["sha256"]:
        raise ValueError("备份清单已修改")
    manifest = json.loads(raw)
    if (
        manifest.get("format", 1) not in (1, 2)
        or manifest["volume_uuid"] != key
        or manifest["source_path"] != p["path"]
        or manifest["dest_path"] != record["dest_path"]
        or manifest["mode"] != record["mode"]
    ):
        raise ValueError("备份清单信息不匹配")
    return manifest


def _previous(cfg, p, mode, key):
    with connect(cfg.db) as c:
        row = c.execute(
            """SELECT * FROM backup_records WHERE project_id=? AND mode=? AND verified=1
                     AND volume_uuid=? ORDER BY id DESC LIMIT 1""",
            (p["id"], mode, key),
        ).fetchone()
    if row and Path(row["dest_path"]).parent == _base(cfg, p, mode):
        dest = Path(row["dest_path"])
        try:
            manifest = _load_manifest(cfg, p, row, dest, key)
            prior = _tree(dest / "files", hash_files=True, legacy=manifest.get("format", 1) == 1)
            if (
                prior["fingerprint"] == manifest["dest_fingerprint"]
                and prior["sha256"] == manifest["sha256"]
            ):
                return dest, prior["hashes"]
        except (OSError, ValueError, KeyError):
            pass
    return None, {}


def _copy_tree(source, target, tree, previous, hashes, log):
    for rel in sorted(tree["dirs"]):
        fs.mkdir(target / rel)
    reused = 0
    fallback = 0
    for index, rel in enumerate(tree["files"], 1):
        src = source / rel
        out = target / rel
        if rel in tree["links"]:
            fs.symlink(tree["links"][rel], out)
            continue
        if index % 1000 == 0:
            log(f"正在复制第 {index} / {len(tree['files'])} 项")
        info = src.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("文件已变化，请重新预览")
        if rel in hashes and hashes[rel] == _digest(src):
            old = previous / "files" / rel
            if not (info.st_mode ^ old.lstat().st_mode) & 0o111:
                try:
                    fs.link(old, out)
                except OSError:
                    fallback += 1
                    if fallback == 1:
                        log("硬链接不可用，已自动降级为普通复制")
                else:
                    reused += 1
                    continue
        with (
            fs.open_file(src, "rb") as reader,
            fs.open_file(out, "xb", permissions=stat.S_IMODE(info.st_mode) & 0o777) as writer,
        ):
            while chunk := reader.read(CHUNK):
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    log(f"复用 {reused} 个文件，硬链接降级 {fallback} 个")
    return reused, fallback


def _save(cfg, p, manifest, raw, inode):
    with connect(cfg.db) as c:
        bid = c.execute(
            """INSERT INTO backup_records(project_id,mode,source_path,dest_path,volume_name,volume_uuid,
                      item_count,total_bytes,manifest_path,verified,created_at)
            VALUES(:project_id,:mode,:source_path,:dest_path,:volume_name,:volume_uuid,:item_count,
                   :total_bytes,:manifest_path,1,:created_at)""",
            manifest,
        ).lastrowid
        c.execute(
            "INSERT INTO backup_seals VALUES(?,?,?)", (bid, inode, hashlib.sha256(raw).hexdigest())
        )
        c.execute(
            """UPDATE projects SET last_backup_at=?,last_backup_path=?,last_backup_status='verified'
                      WHERE id=?""",
            (manifest["created_at"], manifest["dest_path"], p["id"]),
        )
    return dict(backup_id=bid, verified=True, dest=manifest["dest_path"], bytes=manifest["total_bytes"])


def execute_backup(cfg, p, mode, plan, log):
    source = _source(cfg, p, mode)
    identity = _identity(cfg)
    with fs.pin_volume(cfg.mount):
        _check_mount(cfg, identity)
        tree = _inventory(source, p, mode)
        expected = _preview(cfg, p, mode, tree, identity)
        if any(plan.get(k) != v for k, v in expected.items()):
            raise ValueError("项目或目标已有变化，请重新预览")
        head = None
        if p.get("has_git"):
            try:
                head = (
                    _git(source, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).decode().strip()
                    or None
                )
            except (ValueError, RuntimeError, OSError):
                log("无法读取 Git 版本，将按文件清单备份")
        dest = Path(expected["dest"])
        previous, hashes = _previous(cfg, p, mode, identity[0])
        _check_mount(cfg, identity)
        current = cfg.mount
        for name in dest.parent.relative_to(cfg.mount).parts:
            current = current / name
            fs.mkdir(current, exist_ok=True)
        fs.mkdir(dest)
        inode = _inode(dest)
        target = dest / "files"
        fs.mkdir(target)
        log("正在分块复制并校验文件")
        reused, fallback = _copy_tree(source, target, tree, previous, hashes, log)
        _check_mount(cfg, identity)
        log("核对条目数、逻辑字节数和 SHA-256")
        copied = _tree(target, hash_files=True)
        original = _inventory(source, p, mode, hash_files=True)
        if (
            original["files"] != copied["files"]
            or original["dirs"] != copied["dirs"]
            or original["fingerprint"] != tree["fingerprint"]
            or original["sha256"] != copied["sha256"]
            or original["bytes"] != copied["bytes"]
        ):
            raise ValueError("备份内容或任务期间的源文件发生变化，未通过校验")
        manifest = dict(
            format=2,
            project_id=p["id"],
            source_path=p["path"],
            mode=mode,
            dest_path=str(dest),
            volume_name=cfg.archive_label,
            volume_uuid=identity[0],
            manifest_path=str(dest / MANIFEST),
            created_at=now(),
            item_count=len(tree["files"]),
            directory_count=len(tree["dirs"]),
            total_bytes=tree["bytes"],
            excludes=expected["excludes"],
            git_head=head,
            sha256=copied["sha256"],
            fingerprint=tree["fingerprint"],
            dest_fingerprint=copied["fingerprint"],
            link_dest=previous.name if previous else None,
            linked_files=reused,
            copied_fallbacks=fallback,
        )
        raw = encode(manifest).encode()
        _check_mount(cfg, identity)
        with fs.open_file(dest / MANIFEST, "xb") as fp:
            fp.write(raw)
            fp.flush()
            os.fsync(fp.fileno())
        _check_mount(cfg, identity)
        if _inode(dest) != inode:
            raise ValueError("备份目录已替换")
        return _save(cfg, p, manifest, raw, inode)


def verify_cold(cfg, p, record):
    mode = "cold_archive"
    source = _source(cfg, p, mode)
    try:
        identity = _identity(cfg)
        dest = Path(record["dest_path"])
        if (
            record["mode"] != mode
            or record["project_id"] != p["id"]
            or record["verified"] != 1
            or record["source_path"] != p["path"]
            or record["volume_uuid"] != identity[0]
            or dest.parent != _base(cfg, p, mode)
            or record["manifest_path"] != str(dest / MANIFEST)
        ):
            raise ValueError("没有匹配的已校验冷归档")
        inode = _inode(dest)
        manifest = _load_manifest(cfg, p, record, dest, identity[0])
        legacy = manifest.get("format", 1) == 1
        copied = _tree(dest / "files", hash_files=True, legacy=legacy)
        original = _inventory(source, p, mode, hash_files=True, legacy=legacy)
        if (
            original["sha256"] != manifest["sha256"]
            or copied["sha256"] != manifest["sha256"]
            or copied["fingerprint"] != manifest["dest_fingerprint"]
            or original["fingerprint"] != manifest["fingerprint"]
            or len(copied["files"]) != record["item_count"]
            or copied["bytes"] != record["total_bytes"]
        ):
            raise ValueError("冷归档或源项目已变化，请重新备份")
        _check_mount(cfg, identity)
        if _inode(dest) != inode:
            raise ValueError("备份目录已替换")
    except (KeyError, TypeError, OSError) as exc:
        raise ValueError("无法验证冷归档记录或文件") from exc
