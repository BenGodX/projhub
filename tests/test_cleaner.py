import json
import os
import subprocess
from pathlib import Path

import pytest

from app.config import validate_root
from app.db import connect
from app.engines.cleaner import checked_project, plan_clean
from app.store import project, scan


def setup_sample(config):
    scan(config)
    with connect(config.db) as c:
        p = project(c, 1)
    return p, {"item_ids": [p["cleanable_items"][0]["id"]]}


def test_csrf(client):
    for header in [
        {"Host": "evil.test"},
        {"Origin": "null"},
        {"X-ProjHub-Token": "wrong"},
        {"Origin": "http://localhost:8788"},
    ]:
        assert client.post("/api/scan", headers=header, json={}).status_code == 403
    client.headers.pop("Origin")
    assert client.post("/api/scan").status_code == 403
    assert client.get("/", headers={"Host": "other.local"}).status_code == 403


def test_clean(client, config):
    p, params = setup_sample(config)
    root = Path(p["path"])
    url = "/api/projects/1/clean"
    plan = client.post(url, json=params).json()
    assert plan["files"] == ["build/demo.bin"] and plan["bytes"] == 4
    assert (root / "build").exists()
    assert not (root.parent / ".projhub-trash").exists()
    assert client.post(url, json={**params, "dry_run": False}).status_code == 409
    approval = dict(params, confirmation=plan["confirmation"], dry_run=False)
    jid = client.post(url, json=approval).json()["job_id"]
    assert client.post(url, json=approval).status_code == 409
    event = client.get(f"/api/jobs/{jid}/stream").text.strip().split("data: ")[-1]
    job = json.loads(event)
    assert job["status"] == "succeeded", job
    assert (root / "pyproject.toml").is_file() and not (root / "build").exists()
    assert (Path(json.loads(job["result_json"])["trash"]) / "build/demo.bin").read_bytes() == b"1234"
    assert client.get("/api/projects/1").json()["cleanable_bytes"] == 0
    jobs = client.get("/api/jobs").json()
    assert [j["dry_run"] for j in jobs] == [0, 1]


def test_change_after_preview(client, config):
    p, params = setup_sample(config)
    url = "/api/projects/1/clean"
    plan = client.post(url, json=params).json()
    target = Path(p["path"]) / "build/demo.bin"
    target.write_bytes(b"4321")
    jid = client.post(url, json=dict(params, dry_run=False, confirmation=plan["confirmation"])).json()[
        "job_id"
    ]
    assert '"failed"' in client.get(f"/api/jobs/{jid}/stream").text
    assert target.read_bytes() == b"4321"


def test_path_guards(client, config, tmp_path):
    p, params = setup_sample(config)
    for bad in [
        Path("/"),
        Path.home(),
        Path("/Applications"),
        Path.home() / ("Library/Logs" if os.name != "nt" else "AppData/Local"),
    ]:
        with pytest.raises(ValueError):
            validate_root(bad)
    with pytest.raises(ValueError):
        checked_project(config, dict(p, path=str(tmp_path), name=tmp_path.name))
    p["cleanable_items"][0]["rel_path"] = "../build"
    with pytest.raises(ValueError):
        plan_clean(config, p, params["item_ids"])
    root = Path(p["path"])
    (root / "build/.git").mkdir()
    assert client.post("/api/projects/1/clean", json=params).status_code == 409
    (root / "build").rename(tmp_path / "other")
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(root / "build"), str(tmp_path / "other")], check=True
        )
    else:
        (root / "build").symlink_to(tmp_path / "other")
    assert client.post("/api/projects/1/clean", json=params).status_code == 409


def test_tracked(client, config):
    root = config.roots["test"] / "sample"
    for args in (["init", "-b", "main"], ["add", "build/demo.bin"]):
        subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    p, params = setup_sample(config)
    assert client.post("/api/projects/1/clean", json=params).status_code == 409


def test_cold_release(client, config, monkeypatch):
    from app.engines import backup_archive

    p, params = setup_sample(config)
    path = Path(p["path"])
    release = "/api/projects/1/archive/release"
    assert client.post(release, json={"backup_id": 1}).status_code == 409
    url = "/api/projects/1/backup"
    params = {"mode": "cold_archive"}
    assert client.post(url, json=params).status_code == 409 and not config.mount.exists()
    config.mount.mkdir()
    monkeypatch.setattr(backup_archive, "volume_info", lambda cfg: {"VolumeUUID": cfg.uuid})

    def action(url, params):
        plan = client.post(url, json=params).json()
        assert "confirmation" in plan, plan
        jid = client.post(
            url, json=dict(params, dry_run=False, confirmation=plan["confirmation"])
        ).json()["job_id"]
        job = json.loads(client.get(f"/api/jobs/{jid}/stream").text.strip().split("data: ")[-1])
        assert job["status"] == "succeeded", job
        return json.loads(job["result_json"])

    record = action(url, params)
    assert record["verified"] and (path / "build").is_dir()
    result = action(release, {"backup_id": record["backup_id"]})
    pointer = json.loads((path / ".archived_pointer.json").read_text())
    assert (Path(pointer["archive"]) / "files/build/demo.bin").read_bytes() == b"1234"
    assert Path(result["trash"]) == Path(pointer["trash"])
    assert (Path(result["trash"]) / "build/demo.bin").read_bytes() == b"1234"
    assert scan(config)["projects"] == 0
    assert client.get("/api/backups").json()[0]["verified"]
