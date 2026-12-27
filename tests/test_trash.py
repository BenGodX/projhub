"""End-to-end trash operations against isolated scan roots and a simulated backup volume."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.db import connect
from app.engines import backup_archive, cleaner
from app.store import project, scan


def preview(client, url, **params):
    response = client.post(url, json={**params, "dry_run": True})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["confirmation"]
    return data


def submit(client, url, plan, **params):
    return client.post(url, json={**params, "dry_run": False, "confirmation": plan["confirmation"]})


def completion(client, response):
    assert response.status_code == 200, response.text
    jid = response.json()["job_id"]
    stream = client.get(f"/api/jobs/{jid}/stream")
    job = json.loads(stream.text.strip().split("data: ")[-1])
    assert job["status"] == "succeeded", job
    return json.loads(job["result_json"])


def confirmed(client, url, **params):
    plan = preview(client, url, **params)
    return completion(client, submit(client, url, plan, **params))


@pytest.fixture
def sample(client, config):
    scan(config)
    with connect(config.db) as db:
        return project(db, 1)


@pytest.fixture
def batch(config, sample):
    # Use the real cleaner, without queuing an additional HTTP job for each malformed batch.
    ids = [item["id"] for item in sample["cleanable_items"]]
    plan = cleaner.plan_clean(config, sample, ids)
    result = cleaner.execute_clean(config, sample, plan, lambda _: None)
    return Path(result["trash"]).parent


def test_clean_list_conflict_and_restore(client, sample):
    source = Path(sample["path"])
    item = sample["cleanable_items"][0]
    cleaned = confirmed(client, "/api/projects/1/clean", item_ids=[item["id"]])
    payload = Path(cleaned["trash"])
    assert not (source / "build").exists()
    (entry,) = client.get("/api/trash").json()
    assert entry["batch_id"] == payload.parent.name
    assert entry["project_name"] == sample["name"] and entry["source"] == str(source)
    assert entry["created_at"] and entry["items"] == ["build"] and entry["bytes"] == 4
    assert entry["can_restore"] and entry["can_purge"]
    overview = client.get("/api/overview").json()
    assert (overview["trash_count"], overview["trash_bytes"]) == (1, 4)

    url = f"/api/trash/{entry['batch_id']}/restore"
    (source / "build").mkdir()
    target = source / "build/demo.bin"
    target.write_bytes(b"new file")
    (conflict,) = client.get("/api/trash").json()
    assert not conflict["can_restore"] and conflict["reason"] and conflict["can_purge"]
    assert client.post(url, json={"dry_run": True}).status_code == 409
    assert target.read_bytes() == b"new file" and (payload / "build/demo.bin").read_bytes() == b"1234"
    target.unlink()
    target.parent.rmdir()

    plan = preview(client, url)
    assert not target.exists() and (payload / "build/demo.bin").exists()
    assert client.post(url, json={"dry_run": False}).status_code == 409
    completion(client, submit(client, url, plan))
    assert submit(client, url, plan).status_code == 409
    assert target.read_bytes() == b"1234" and not payload.parent.exists()
    assert client.get("/api/trash").json() == []
    assert client.get("/api/overview").json()["trash_bytes"] == 0


def test_purge_is_single_batch_one_time_and_audited(client, batch):
    other = batch.with_name("b" * 24)
    shutil.copytree(batch, other)
    url = f"/api/trash/{batch.name}/purge"
    plan = preview(client, url)
    assert plan["bytes"] == 4 and (batch / "payload/build/demo.bin").is_file()
    assert client.post(url, json={"dry_run": False}).status_code == 409
    assert submit(client, f"/api/trash/{other.name}/purge", plan).status_code == 409
    assert batch.exists() and other.exists()

    plan = preview(client, url)
    assert submit(client, f"/api/trash/{batch.name}/restore", plan).status_code == 409
    plan = preview(client, url)
    completion(client, submit(client, url, plan))
    assert submit(client, url, plan).status_code == 409
    assert not batch.exists()
    assert (other / "payload/build/demo.bin").read_bytes() == b"1234"
    (remaining,) = client.get("/api/trash").json()
    assert remaining["batch_id"] == other.name
    audit = [job for job in client.get("/api/jobs").json() if job["job_type"] == "trash/purge"]
    assert {job["dry_run"] for job in audit} == {0, 1}
    assert audit[0]["status"] == "succeeded" and batch.name in str(audit[0])
    assert plan["confirmation"] not in str(audit)


@pytest.mark.parametrize("action", ["restore", "purge"])
def test_change_after_preview_stops_execution(client, batch, action):
    url = f"/api/trash/{batch.name}/{action}"
    plan = preview(client, url)
    item = batch / "payload/build/demo.bin"
    item.write_bytes(b"changed after the preview")
    response = submit(client, url, plan)
    assert response.status_code == 409
    assert item.read_bytes() == b"changed after the preview"
    assert submit(client, url, plan).status_code == 409


def reject_both(client, batch):
    (entry,) = client.get("/api/trash").json()
    assert entry["batch_id"] == batch.name
    assert not entry["can_restore"] and not entry["can_purge"] and entry["reason"]
    for action in ("restore", "purge"):
        response = client.post(f"/api/trash/{batch.name}/{action}", json={"dry_run": True})
        assert response.status_code == 409, response.text
    assert batch.exists()


@pytest.mark.parametrize("case", ["source", "escape", "absolute", "duplicate", "undeclared", "metadata"])
def test_reject_tampered_paths_and_manifests(client, batch, tmp_path, case):
    outside = tmp_path / "unrelated/build"
    outside.mkdir(parents=True)
    sentinel = outside / "important.txt"
    sentinel.write_bytes(b"keep")
    path = batch / "restore.json"
    meta = json.loads(path.read_bytes())
    if case == "source":
        meta["source"] = str(outside.parent)
    elif case == "escape":
        meta["items"] = ["../build"]
    elif case == "absolute":
        meta["items"] = [outside.as_posix()]
    elif case == "duplicate":
        meta["items"] = ["build", "build"]
    elif case == "undeclared":
        (batch / "payload/extra").touch()
    else:
        meta["source"] = None
    path.write_bytes(json.dumps(meta).encode())
    reject_both(client, batch)
    assert sentinel.read_bytes() == b"keep"
    assert (batch / "payload/build/demo.bin").read_bytes() == b"1234"


def directory_link(path, diverted):
    if os.name == "nt":
        subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", "mklink", "/J", str(path), str(diverted)], check=True
        )
    else:
        path.symlink_to(diverted, target_is_directory=True)


def test_purge_never_follows_links_inside_recycled_tree(client, batch, tmp_path):
    outside = tmp_path / "unrelated"
    outside.mkdir()
    sentinel = outside / "keep"
    sentinel.write_bytes(b"important data")
    directory_link(batch / "payload/build/link", outside)
    if os.name == "nt":
        reject_both(client, batch)
    else:
        confirmed(client, f"/api/trash/{batch.name}/purge")
        assert not batch.exists()
    assert sentinel.read_bytes() == b"important data"


@pytest.mark.parametrize("location", ["batch", "payload", "item"])
def test_no_symlink_or_junction_redirection(client, batch, tmp_path, location):
    path = {"batch": batch, "payload": batch / "payload", "item": batch / "payload/build"}[location]
    diverted = tmp_path / "diverted"
    path.rename(diverted)
    directory_link(path, diverted)
    reject_both(client, batch)
    assert next(diverted.rglob("demo.bin")).read_bytes() == b"1234"


def test_duplicate_batch_id_across_scan_roots(client, config, batch, tmp_path, monkeypatch):
    other_root = tmp_path / "second"
    monkeypatch.setitem(config.roots, "second", other_root)
    other = other_root / ".projhub-trash" / batch.name
    other.parent.mkdir(mode=0o700, parents=True)
    shutil.copytree(batch, other)
    reject_both(client, batch)
    assert (other / "payload/build/demo.bin").read_bytes() == b"1234"


def test_archive_pointer_restoration(client, config, sample, monkeypatch):
    source = Path(sample["path"])
    config.mount.mkdir()
    monkeypatch.setattr(backup_archive, "volume_info", lambda cfg: {"uuid": cfg.uuid})
    monkeypatch.setattr("app.scanners.toolchain.volume_info", lambda cfg: {"uuid": cfg.uuid})
    backup = confirmed(client, "/api/projects/1/backup", mode="cold_archive")
    release = confirmed(client, "/api/projects/1/archive/release", backup_id=backup["backup_id"])
    pointer = source / ".archived_pointer.json"
    saved_pointer = pointer.read_bytes()
    archived = Path(release["archive"]) / "files/build/demo.bin"
    (entry,) = client.get("/api/trash").json()
    assert entry["can_restore"] and entry["items"] == [source.name]
    url = f"/api/trash/{entry['batch_id']}/restore"
    pointer.write_bytes(b'{"trash":"different"}')
    assert client.post(url, json={}).status_code == 409
    assert (Path(release["trash"]) / "build/demo.bin").exists()
    pointer.write_bytes(saved_pointer)
    confirmed(client, url)
    assert not pointer.exists() and not Path(release["trash"]).exists()
    assert (source / "build/demo.bin").read_bytes() == archived.read_bytes() == b"1234"
    assert client.get("/api/trash").json() == []
    assert client.get("/api/projects/1").json()["lifecycle_status"] == "active"


def test_purge_rejects_same_length_edit_with_preserved_mtime(client, batch):
    item = batch / "payload/build/demo.bin"
    url = f"/api/trash/{batch.name}/purge"
    plan = preview(client, url)
    old = item.stat()
    item.write_bytes(b"9876")
    os.utime(item, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert submit(client, url, plan).status_code == 409
    assert item.read_bytes() == b"9876"
