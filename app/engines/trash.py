"""Validate locally produced batches, restore exclusively, or remove enumerated leaves."""

import json
import os
import re
import stat
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from app.config import BASE
from app.db import connect
from app.engines.cleaner import TRASH, inventory
from app.platform import fs
from app.scanners.size_analyzer import CATEGORIES

BATCH = re.compile(r"[0-9a-f]{24}")
POINTER = ".archived_pointer.json"


def locations(cfg):
    found = defaultdict(list)
    for root in set(cfg.roots.values()):
        try:
            folder = fs.validate_root(root) / TRASH
            if not folder.exists():
                continue
            fs.assert_safe(folder, must_exist=True)
            if not fs.private(folder) or folder.stat().st_dev != root.stat().st_dev:
                continue
            for name in fs.listdir(folder):
                if BATCH.fullmatch(name):
                    found[name].append(folder / name)
        except (ValueError, RuntimeError, OSError):
            continue
    return found


def _read(path):
    fs.assert_safe(path, must_exist=True)
    if not fs.owned(path) or path.lstat().st_nlink != 1 or path.lstat().st_size > 4 * 1024 * 1024:
        raise ValueError("回收清单不安全")
    with fs.open_file(path, "rb") as stream:
        data = json.loads(stream.read(4 * 1024 * 1024 + 1))
    if not isinstance(data, dict):
        raise ValueError("回收清单格式错误")
    return data


def _layout(payload, items, archive):
    # Match the entire tree above each item. No undeclared siblings or overlapping entries.
    expected = defaultdict(set)
    for item in items:
        if any(p in items for p in item.parents):
            raise ValueError("回收项相互重叠")
        if any(p.casefold() in {".git", POINTER, TRASH} for p in item.parts):
            raise ValueError("回收项越界")
        path = fs.assert_safe(payload / item, must_exist=True)
        if not archive and not (
            (path.is_dir() and item.name in CATEGORIES)
            or (path.is_file() and item.suffix.lower() in {".exe", ".msi", ".dmg", ".pkg"})
        ):
            raise ValueError("回收项类型异常")
        while path != payload:
            expected[path.parent].add(path.name)
            path = path.parent
    for parent, children in expected.items():
        if parent.stat().st_dev != payload.stat().st_dev or set(fs.listdir(parent)) != children:
            raise ValueError("回收内容与清单不一致")
    return sorted(expected, key=lambda p: -len(p.parts))


def _destinations(source, payload, items, archive):
    if archive:
        if not source.parent.is_dir() or source.parent.stat().st_dev != payload.stat().st_dev:
            raise ValueError("原项目上级目录不存在")
        if os.path.lexists(source) and (
            not source.is_dir()
            or fs.listdir(source) != [POINTER]
            or _read(source / POINTER).get("trash") != str(payload / source.name)
        ):
            raise ValueError("原位置存在同名项目或归档指针不匹配")
        return
    if not source.is_dir() or os.path.lexists(source / POINTER):
        raise ValueError("原项目已归档或不存在")
    for item in items:
        target = fs.assert_safe(source / item)
        if os.path.lexists(target):
            raise ValueError(f"原位置已存在 {item.as_posix()}，拒绝覆盖")
        for parent in item.parents:
            dest = source / parent
            if dest.exists() and (
                not dest.is_dir()
                or dest.stat().st_dev != payload.stat().st_dev
                or (dest != source and os.path.lexists(dest / ".git"))
            ):
                raise ValueError("原位置不安全或存在嵌套仓库")


def inspect_batch(cfg, batch_id, paths=None):
    if not BATCH.fullmatch(batch_id):
        raise ValueError("无效批次编号")
    matches = (locations(cfg) if paths is None else paths).get(batch_id, [])
    if len(matches) != 1:
        raise ValueError("未找到唯一合法批次")
    batch = matches[0]
    payload = batch / "payload"
    dev = batch.parent.stat().st_dev
    for directory in (batch, payload):
        fs.assert_safe(directory, must_exist=True)
        if not fs.private(directory) or directory.stat().st_dev != dev:
            raise ValueError("回收目录权限或设备异常")
    if set(fs.listdir(batch)) != {"restore.json", "payload"}:
        raise ValueError("批次目录含未知文件")
    meta = _read(batch / "restore.json")
    source = fs.assert_safe(Path(meta["source"]))
    if (
        not any(source.is_relative_to(fs.validate_root(root)) for root in cfg.roots.values())
        or BASE.is_relative_to(source)
        or source.is_relative_to(BASE)
        or cfg.db.is_relative_to(source)
        or any(name.casefold() in {TRASH, ".git"} for name in source.parts)
        or batch.is_relative_to(source)
    ):
        raise ValueError("来源项目不在允许范围")
    datetime.fromisoformat(meta["created_at"])
    if not isinstance(meta["items"], list) or not meta["items"]:
        raise ValueError("回收项缺失")
    items = {fs.relative(item) for item in meta["items"]}
    if len(items) != len(meta["items"]) or meta.get("kind") not in {None, "clean", "archive"}:
        raise ValueError("回收清单异常")
    with connect(cfg.db) as c:
        row = c.execute(
            "SELECT id,lifecycle_status FROM projects WHERE path=?", (str(source),)
        ).fetchone()
    archive = meta.get("kind") == "archive" or (
        "kind" not in meta
        and meta["items"] == [source.name]
        and (
            os.path.lexists(source / POINTER) or (row and row["lifecycle_status"] == "archived_external")
        )
    )
    if archive and (
        meta["items"] != [source.name]
        or not (payload / source.name).is_dir()
        or any(p.is_relative_to(source) for p in cfg.roots.values())
    ):
        raise ValueError("归档批次无效")
    scaffolds = _layout(payload, items, archive)
    # Listing is stat-only. Previews and confirmation also bind every regular file's content.
    nodes = [] if paths is None else None
    summary = inventory(payload, meta["items"], bool(archive), nodes=nodes, hash_files=nodes is not None)
    reason = ""
    try:
        _destinations(source, payload, items, archive)
    except (ValueError, OSError, RuntimeError) as error:
        reason = str(error) if isinstance(error, ValueError) else "无法核对原位置"
    info = dict(
        batch_id=batch_id,
        project_id=row["id"] if row else None,
        project_name=source.name,
        source=str(source),
        created_at=meta["created_at"],
        items=meta["items"],
        bytes=summary["bytes"],
        can_restore=not reason,
        reason=reason,
        can_purge=True,
    )
    return info, summary, batch, nodes, scaffolds, bool(archive)


def batches(cfg):
    paths = locations(cfg)
    result = []
    for key in paths:
        try:
            result.append(inspect_batch(cfg, key, paths)[0])
        except (KeyError, OSError, RuntimeError, ValueError, TypeError):
            result.append(
                dict(
                    batch_id=key,
                    project_id=None,
                    project_name="异常批次",
                    source="",
                    created_at=None,
                    items=[],
                    bytes=0,
                    can_restore=False,
                    can_purge=False,
                    reason="批次不完整、重复或路径不安全，请手动核对。",
                )
            )
    return sorted(result, key=lambda x: x["created_at"] or "", reverse=True)


def prepare(cfg, key, action):
    info, summary, batch, nodes, scaffolds, archive = inspect_batch(cfg, key)
    if action == "restore" and not info["can_restore"]:
        raise ValueError(info["reason"])
    plan = {
        **info,
        **summary,
        "archive": archive,
        "batch": str(batch),
        "dest": info["source"] if action == "restore" else str(batch),
        "command": "还原到原位置，不覆盖任何同名项。"
        if action == "restore"
        else "永久删除本批次，无法撤销。",
    }
    return plan, (batch, nodes, scaffolds)


def _restore(plan, batch, log):
    source = Path(plan["source"])
    payload = batch / "payload"
    moved = []
    parked = batch / "pointer"
    try:
        if plan["archive"] and source.exists():
            fs.move(source, parked)
            moved.append((parked, source))
            if fs.listdir(parked) != [POINTER] or _read(parked / POINTER).get("trash") != str(
                payload / source.name
            ):
                raise ValueError("归档指针已变化")
        for name in plan["items"]:
            target = source if plan["archive"] else source / name
            fs.mkdir(target.parent, parents=True, exist_ok=True)
            fs.move(payload / name, target)
            moved.append((target, payload / name))
            log(f"已还原 {name}")
    except Exception:
        for new, old in reversed(moved):
            fs.move(new, old)
        raise
    if plan["archive"] and parked.exists():
        fs.remove_entry(parked / POINTER)
        fs.remove_entry(parked, empty_dir=True)


def execute(plan, context, action, log):
    batch, nodes, scaffolds = context
    log(f"{plan['project_name']} · {plan['batch_id']} · {plan['bytes']} 字节")
    if action == "restore":
        _restore(plan, batch, log)
    elif action == "purge":
        # Only unlink inventory leaves. Even a symlink inside a virtualenv is never followed.
        for path, info in nodes:
            if (
                not path.is_relative_to(batch / "payload")
                or not os.path.samestat(info, path.lstat())
                or fs.is_junction(path)
            ):
                raise ValueError("回收内容已变化，停止删除")
            fs.remove_entry(path, empty_dir=stat.S_ISDIR(info.st_mode))
        log("已永久清空本批次")
    else:
        raise ValueError("不支持的回收操作")
    for directory in scaffolds:
        fs.remove_entry(directory, empty_dir=True)
    fs.remove_entry(batch / "restore.json")
    fs.remove_entry(batch, empty_dir=True)
    return dict(batch_id=batch.name, bytes=plan["bytes"], project_name=plan["project_name"])
