import time

from app.engines.advisor import project_rules, tool_rules


def test_rules(config):
    p = dict(
        last_modified_at="2020-01-01T00:00:00+00:00",
        total_bytes=512 << 20,
        git_dir_bytes=101 << 20,
        cleanable_bytes=240 << 20,
        project_type="python",
        git_dirty_count=1,
        git_untracked_count=0,
        source_est_bytes=10,
        has_git=True,
        secret_risk_count=1,
        large_file_count=1,
        over_github_limit_count=1,
        is_nested_git=True,
    )

    def codes():
        return {r["rule_code"] for r in project_rules(p, config.thresholds)}

    assert codes() == {
        "CLEAN_BUILD_ARTIFACTS",
        "COMMIT_DIRTY_CHANGES",
        "FIX_GIT_BLOAT",
        "BACKUP_TO_EXTERNAL_ONLY",
        "COLD_ARCHIVE_CANDIDATE",
        "NESTED_GIT_WARNING",
        "SECRET_RISK",
    }
    p.update(
        large_file_count=0,
        over_github_limit_count=0,
        secret_risk_count=0,
        git_dir_bytes=10,
        is_nested_git=False,
    )
    assert "PUSH_TO_GITHUB_PRIVATE" in codes()
    p.update(has_git=False)
    assert "INIT_GIT_REPO" in codes()
    assert (
        tool_rules([dict(name="SDK", bytes=3 << 30)], config.thresholds)[0]["rule_code"]
        == "DUPLICATE_TOOLCHAIN"
    )


def wait_job(client, response):
    jid = response.json()["job_id"]
    for _ in range(200):
        row = client.get(f"/api/jobs/{jid}").json()
        if row["status"] not in ("queued", "running"):
            assert row["status"] == "succeeded", row
            return row
        time.sleep(0.02)
    raise AssertionError("job timed out")


def test_monitor(client):
    for page in [
        "/",
        "/projects",
        "/jobs",
        "/sync",
        "/toolchains",
        "/static/style.css",
        "/static/app.js",
    ]:
        assert client.get(page).status_code == 200
    wait_job(client, client.post("/api/scan", json={}))
    assert client.get("/api/overview").json()["kpi"] == dict(
        projects=1, git_count=0, cleanable_bytes=4, alerts=0, improvements=1
    )
    (p,) = client.get("/api/projects?has_remote=false&root_group=test&min_cleanable=4").json()
    assert not client.get("/api/projects?dirty=true").json()
    assert not client.get("/api/projects?has_git=true").json()
    d = client.get("/api/projects/" + str(p["id"])).json()
    assert d["cleanable_items"][0]["rel_path"] == "build"
    assert d["recommendations"][0]["rule_code"] == "INIT_GIT_REPO"
    rid = d["recommendations"][0]["id"]
    assert client.post(f"/api/recommendations/{rid}/dismiss").json()["status"] == "dismissed"
    wait_job(client, client.post("/api/scan", json={"project_id": p["id"]}))
    assert not client.get("/api/recommendations").json()
    assert client.post(f"/api/recommendations/{rid}/dismiss").json()["status"] == "open"
    assert len(client.get("/api/toolchains/history").json()) == 1
    assert client.get("/api/projects/9999").status_code == 404


def test_priority_groups_and_named_jobs(client, config):
    from app.db import connect

    wait_job(client, client.post("/api/scan", json={}))
    result = wait_job(client, client.post("/api/scan", json={"project_id": 1}))
    assert result["project_name"] == client.get("/api/jobs").json()[0]["project_name"] == "sample"
    threshold = config.thresholds["clean_mb"] * 1024**2
    for level, amount, expected in [
        ("critical", 0, True),
        ("high", 0, True),
        ("medium", threshold, True),
        ("medium", threshold - 1, False),
        ("low", 0, False),
    ]:
        with connect(config.db) as c:
            c.execute("UPDATE recommendations SET severity=?,est_reclaim_bytes=?", (level, amount))
        data = client.get("/api/overview").json()
        assert data["clean_threshold"] == threshold
        assert data["kpi"]["alerts"] == int(expected)
        assert data["kpi"]["improvements"] == int(not expected)
        assert data["recommendations"][0]["priority"] is expected
        assert client.get("/api/projects").json()[0]["priority"] is expected
    assert client.get("/trash").status_code == 200
