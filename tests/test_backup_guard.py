import hashlib
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import load_settings
from app.db import connect, initialize
from app.engines import backup_archive as archive
from app.platform import fs


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / "workspace"
    source = root / "demo"
    mount = tmp_path / "external"
    (source / "build").mkdir(parents=True)
    (source / "dist").mkdir()
    (source / "empty").mkdir()
    (source / "测试 name").write_bytes(b"code")
    (source / "build" / "junk").write_bytes(b"junk")
    (source / "dist" / "done.apk").write_bytes(b"apk")
    cfg = replace(
        load_settings(tmp_path),
        mount=mount,
        uuid="TEST",
        archive_base=Path("Backups/Projects"),
        roots={"test/group": root},
        db=tmp_path / "data/db",
    )
    initialize(cfg.db)
    p = dict(
        id=1,
        lifecycle_status="active",
        name=source.name,
        path=str(source),
        root_group="test/group",
        project_type="python",
    )
    with connect(cfg.db) as c:
        c.execute("INSERT INTO projects(id,name,path,root_group) VALUES(:id,:name,:path,:root_group)", p)
    return cfg, p, source


@pytest.fixture
def mounted(sample, monkeypatch):
    cfg, p, src = sample
    cfg.mount.mkdir()
    monkeypatch.setattr(archive, "volume_info", lambda cfg: {"VolumeUUID": cfg.uuid})
    return cfg, p, src


def backup(cfg, p, mode="cold_archive"):
    plan = archive.plan_backup(cfg, p, mode)
    result = archive.execute_backup(cfg, p, mode, plan, lambda msg: None)
    assert result["verified"]
    with connect(cfg.db) as c:
        assert c.execute("SELECT last_backup_status FROM projects").fetchone()[0] == "verified"
        return dict(
            c.execute("SELECT * FROM backup_records WHERE id=?", (result["backup_id"],)).fetchone()
        )


def test_unmounted(sample):
    cfg, p, _ = sample
    with pytest.raises(ValueError, match="未挂载"):
        archive.plan_backup(cfg, p, "cold_archive")
    with pytest.raises(ValueError, match="未挂载"):
        archive.execute_backup(cfg, p, "cold_archive", {}, print)
    assert not cfg.mount.exists()


@pytest.mark.parametrize("field,value", [("uuid", "OTHER"), ("uuid", "")])
def test_bad_disk(sample, monkeypatch, field, value):
    from app.platform import volume

    cfg, p, _ = sample
    cfg.mount.mkdir()
    monkeypatch.setattr(volume, "_identity", lambda m: {"uuid": "TEST", "label": ""})
    with pytest.raises(ValueError, match="UUID|卷标"):
        archive.plan_backup(replace(cfg, **{field: value}), p, "mirror_backup")
    assert not list(cfg.mount.iterdir())


def test_outside_and_symlink(mounted):
    cfg, p, src = mounted
    with pytest.raises(ValueError):
        archive.plan_backup(cfg, {**p, "path": str(src.parent.parent)}, "mirror_backup")
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(cfg.mount / cfg.archive_base.parts[0]), str(src)],
            check=True,
        )
    else:
        (cfg.mount / cfg.archive_base.parts[0]).symlink_to(src, target_is_directory=True)
    with pytest.raises(ValueError):
        archive.plan_backup(cfg, p, "mirror_backup")
    assert not (src / "Projects").exists()


def test_dry_run_and_race(mounted):
    cfg, p, src = mounted
    plan = archive.plan_backup(cfg, p, "snapshot_backup")
    assert plan == archive.plan_backup(cfg, p, "snapshot_backup") and plan["bytes"] == 7
    assert set(plan["files"]) == {"测试 name", "dist/done.apk"}
    assert not list(cfg.mount.iterdir())
    (src / "new").write_text("x")
    with pytest.raises(ValueError, match="预览"):
        archive.execute_backup(cfg, p, "snapshot_backup", plan, print)
    assert not list(cfg.mount.iterdir())


def test_snapshot_incremental_and_release(mounted):
    cfg, p, src = mounted
    one = backup(cfg, p, "snapshot_backup")
    (src / "dist" / "done.apk").write_bytes(b"new")
    two = backup(cfg, p, "snapshot_backup")
    first = Path(one["dest_path"]) / "files"
    second = Path(two["dest_path"]) / "files"
    assert not (first / "build").exists()
    assert (first / "dist" / "done.apk").read_bytes() == b"apk"
    assert (second / "dist" / "done.apk").read_bytes() == b"new"
    assert (first / "测试 name").samefile(second / "测试 name")
    assert json.loads(Path(two["manifest_path"]).read_text())["link_dest"] == first.parent.name
    release = backup(cfg, p, "artifacts_only")
    assert release["item_count"] == 1
    assert "Releases" in Path(release["dest_path"]).parts


def test_cold_verify(mounted):
    cfg, p, src = mounted
    if os.name != "nt":
        (src / "broken").symlink_to("missing")
    record = backup(cfg, p)
    assert record["item_count"] == (3 if os.name == "nt" else 4)
    files = Path(record["dest_path"]) / "files"
    if os.name != "nt":
        assert (files / "broken").is_symlink()
    assert (files / "empty").is_dir()
    archive.verify_cold(cfg, p, record)
    for change in [{"mode": "snapshot_backup"}, {"verified": 0}, {"volume_uuid": "bad"}]:
        with pytest.raises(ValueError):
            archive.verify_cold(cfg, p, {**record, **change})
    (files / "测试 name").write_bytes(b"evil")
    with pytest.raises(ValueError, match="变化"):
        archive.verify_cold(cfg, p, record)


def test_cold_source_changed_and_manifest_replaced(mounted):
    cfg, p, src = mounted
    record = backup(cfg, p)
    (src / "new").write_text("changed")
    with pytest.raises(ValueError, match="变化"):
        archive.verify_cold(cfg, p, record)
    Path(record["manifest_path"]).write_text("{}")
    with pytest.raises(ValueError, match="清单"):
        archive.verify_cold(cfg, p, record)


def test_trash(mounted):
    cfg, p, src = mounted
    (src / ".projhub-trash").mkdir()
    assert ".projhub-trash" in archive.plan_backup(cfg, p, "snapshot_backup")["excludes"]
    with pytest.raises(ValueError, match="回收站"):
        archive.plan_backup(cfg, p, "mirror_backup")


def test_disconnected_during_confirmation(mounted, monkeypatch):
    cfg, p, _ = mounted
    plan = archive.plan_backup(cfg, p, "mirror_backup")
    calls = 0

    def disconnect(cfg):
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise ValueError("未挂载")

    monkeypatch.setattr(archive, "volume_info", disconnect)
    with pytest.raises(ValueError, match="未挂载"):
        archive.execute_backup(cfg, p, "mirror_backup", plan, print)
    assert not list(cfg.mount.iterdir())


def test_fail_closed_on_inconsistent_copy(mounted, monkeypatch):
    cfg, p, _ = mounted
    original = archive._copy_tree

    def corrupt(source, target, *args):
        result = original(source, target, *args)
        (target / "测试 name").write_bytes(b"oops")
        return result

    monkeypatch.setattr(archive, "_copy_tree", corrupt)
    with pytest.raises(ValueError, match="备份内容"):
        backup(cfg, p, "mirror_backup")
    with connect(cfg.db) as c:
        assert c.execute("SELECT count(*) FROM backup_records").fetchone()[0] == 0


def test_fallback_without_hard_links(mounted, monkeypatch):
    cfg, p, src = mounted
    first = backup(cfg, p)

    def no_links(*args, **kwargs):
        raise OSError("exFAT")

    monkeypatch.setattr(os, "link", no_links)
    logs = []
    plan = archive.plan_backup(cfg, p, "cold_archive")
    result = archive.execute_backup(cfg, p, "cold_archive", plan, logs.append)
    assert result["verified"] and any("降级为普通复制" in line for line in logs)
    saved = Path(result["dest"]) / "files/测试 name"
    assert saved.read_bytes() == b"code" and not saved.samefile(
        Path(first["dest_path"]) / "files/测试 name"
    )
    assert json.loads((Path(result["dest"]) / archive.MANIFEST).read_bytes())["copied_fallbacks"] == 3


def test_disabled(sample):
    cfg, p, _ = sample
    with pytest.raises(ValueError, match="未配置"):
        archive.plan_backup(replace(cfg, mount=None), p, "snapshot_backup")


def test_copy_respects_chunk_size_and_reuses_verified_content(mounted, monkeypatch):
    cfg, p, src = mounted
    (src / "chunk.bin").write_bytes(b"0123456789" * 1000)
    monkeypatch.setattr(archive, "CHUNK", 17)
    record = backup(cfg, p)
    old = Path(record["dest_path"]) / "files/chunk.bin"
    before = old.stat()
    old.write_bytes(b"x" * before.st_size)
    os.utime(old, ns=(before.st_atime_ns, before.st_mtime_ns))
    restored = Path(backup(cfg, p)["dest_path"]) / "files/chunk.bin"
    assert restored.read_bytes() == (src / "chunk.bin").read_bytes() and not old.samefile(restored)


def test_recheck_mount_before_any_creation(mounted, monkeypatch):
    cfg, p, _ = mounted
    plan = archive.plan_backup(cfg, p, "mirror_backup")
    create = fs.mkdir

    def replace_volume(*a, **kw):
        cfg.mount.rename(cfg.mount.with_name("unmounted"))
        cfg.mount.mkdir()
        return create(*a, **kw)

    monkeypatch.setattr(fs, "mkdir", replace_volume)
    with pytest.raises(ValueError, match="替换|断开"):
        archive.execute_backup(cfg, p, "mirror_backup", plan, print)
    assert not list(cfg.mount.iterdir())


def test_legacy_seal_still_validated(mounted):
    cfg, p, src = mounted
    record = backup(cfg, p)
    dest = Path(record["dest_path"])
    copied = dest / "files"
    if os.name != "nt":
        for item in copied.rglob("*"):
            item.chmod((src / item.relative_to(copied)).stat().st_mode & 0o777)
    legacy = archive._tree(copied, hash_files=True, legacy=True)
    path = Path(record["manifest_path"])
    metadata = json.loads(path.read_bytes())
    metadata.pop("format")
    metadata.update(sha256=legacy["sha256"], dest_fingerprint=legacy["fingerprint"])
    raw = json.dumps(metadata).encode()
    path.write_bytes(raw)
    with connect(cfg.db) as c:
        c.execute(
            "UPDATE backup_seals SET sha256=? WHERE backup_id=?",
            (hashlib.sha256(raw).hexdigest(), record["id"]),
        )
    archive.verify_cold(cfg, p, record)
    (copied / "测试 name").write_bytes(b"oops")
    with pytest.raises(ValueError, match="变化"):
        archive.verify_cold(cfg, p, record)
