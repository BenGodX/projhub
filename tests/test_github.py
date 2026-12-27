import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from app.engines import github_sync as gh
from app.store import scan


def git(path, *args):
    return (
        subprocess.run(
            [
                "git",
                "-C",
                str(path),
                "-c",
                f"core.hooksPath={os.devnull}",
                "-c",
                "user.name=Tester",
                "-c",
                "user.email=test@localhost",
                *args,
            ],
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )


@pytest.fixture
def repo(config):
    path = config.roots["test"] / "sample"
    git(path, "init", "-b", "main")
    (path / ".gitignore").write_text("build/\n")
    git(path, "add", ".")
    git(path, "commit", "-m", "First")
    return path


@pytest.mark.parametrize("kind", ["missing", "large", "secret", "history", "content"])
def test_gate(repo, kind):
    head = git(repo, "rev-parse", "HEAD")
    if kind == "missing":
        (repo / ".gitignore").unlink()
    if kind == "large":
        with (repo / "tool.bin").open("wb") as f:
            f.truncate((95 << 20) + 1)
    if kind in ("secret", "history"):
        (repo / ".env").write_text("demo")
        if kind == "history":
            git(repo, "add", ".env")
            git(repo, "commit", "-m", "add")
            git(repo, "rm", ".env")
            git(repo, "commit", "-m", "remove")
            head = git(repo, "rev-parse", "HEAD")
    if kind == "content":
        (repo / "PauseToken.cs").write_bytes(b"ghp_" + b"x" * 36)
        git(repo, "add", ".")
        git(repo, "commit", "-m", "add")
        head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError):
        gh.pre_push(repo, head)


def fake_api(monkeypatch, remote, private=True):
    writes = []
    token = "fixture_only_access"
    data = {"private": private, "full_name": "demo/project"}

    def handler(request):
        assert request.headers["Authorization"] == "Bearer " + token
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "demo"}, headers={"X-RateLimit-Remaining": "987"})
        if request.url.path == "/user/repos":
            assert request.method == "POST"
            writes.append(json.loads(request.content))
            return httpx.Response(201, json=data)
        if request.url.path == "/repos/demo/project/branches/main":
            return httpx.Response(200, json={"commit": {"sha": remote}})
        assert request.url.path == "/repos/demo/project"
        return httpx.Response(200, json=data)

    monkeypatch.setattr(gh, "read_token", lambda: token)
    monkeypatch.setattr(
        gh,
        "client",
        lambda t: httpx.Client(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer " + t},
            transport=httpx.MockTransport(handler),
        ),
    )
    return writes, token


def finish(client, r):
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    result = json.loads(client.get(f"/api/jobs/{jid}/stream").text.strip().split("data: ")[-1])
    assert result["status"] == "succeeded", result
    return result


def test_publish_transport_and_check(repo, config, client, monkeypatch):
    scan(config)
    head = git(repo, "rev-parse", "HEAD")
    writes, token = fake_api(monkeypatch, head)
    original = subprocess.run
    calls = []

    def intercept(cmd, *args, **kwargs):
        if "push" not in cmd:
            return original(cmd, *args, **kwargs)
        env = kwargs["env"]
        ask = Path(env["GIT_ASKPASS"])
        assert token not in str(cmd) and token not in ask.read_text()
        assert token not in (ask.parent / ".git/config").read_text()
        assert "https://github.com/demo/project.git" in cmd
        assert head + ":refs/heads/main" in cmd
        call = (
            [env["COMSPEC"], "/d", "/c", str(ask), "Password"] if os.name == "nt" else [ask, "Password"]
        )
        assert original(call, env=env, capture_output=True).stdout.strip() == token.encode()
        assert (
            original(["git", "cat-file", "-t", head], env=env, capture_output=True).stdout.strip()
            == b"commit"
        )
        calls.append(ask)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(gh.subprocess, "run", intercept)
    url = "/api/projects/1/github/publish"
    args = {"repo_name": "project"}
    assert client.post("/api/github/test").json()["remaining"] == "987"
    assert client.post(url, json=dict(args, private=False)).status_code == 422
    response = client.post(url, json=args)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert not writes and not calls and token not in str(plan)
    assert ".gitignore" in plan["files"]
    assert git(repo, "remote") == ""
    finish(client, client.post(url, json=dict(args, dry_run=False, confirmation=plan["confirmation"])))
    assert len(calls) == 1 and not calls[0].exists()
    assert writes == [dict(name="project", private=True, auto_init=False)]
    assert git(repo, "remote", "get-url", "origin") == "https://github.com/demo/project.git"
    assert git(repo, "rev-parse", "@{upstream}") == head
    assert token not in (repo / ".git/config").read_text()
    assert token not in client.get("/api/jobs").text
    finish(client, client.post("/api/github/check"))
    assert client.get("/api/github/status").json()[0]["status"] == "identical"
    (repo / "new.py").write_text("print(1)")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "new")
    scan(config)
    finish(client, client.post("/api/github/check"))
    status = client.get("/api/github/status").json()[0]
    assert status["status"] == "ahead" and status["ahead"] == 1 and status["commits"][0].endswith("new")
    fake_api(monkeypatch, head, False)
    assert client.post("/api/projects/1/github/push", json={}).status_code == 409


def test_link_public_refused(repo, config, client, monkeypatch):
    scan(config)
    fake_api(monkeypatch, "", False)
    response = client.post("/api/projects/1/github/link", json={"repo_name": "demo/project"})
    assert response.status_code == 409
    assert git(repo, "remote") == ""


def test_local_api(client, config):
    scan(config)
    args = {"message": "演示本地提交", "author_name": "Demo", "author_email": "demo@example.org"}
    url = "/api/projects/1/git/init"
    resp = client.post(url, json=args)
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert "pyproject.toml" in plan["files"]
    finish(client, client.post(url, json=dict(args, dry_run=False, confirmation=plan["confirmation"])))
    assert client.get("/api/projects/1").json()["has_git"]
    assert "demo@example.org" not in client.get("/api/jobs").text


def test_history_uses_path_exception_without_disabling_content_gate(repo):
    (repo / "PauseToken.cs").write_text("public class PauseToken {}")
    (repo / "AuthToken.ts").write_text("export type AuthToken = string")
    (repo / "api_token.json").write_bytes(b"{}")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "types")
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="敏感"):
        gh.pre_push(repo, head)
    files, _ = gh.pre_push(repo, head, ("api_token.json",))
    assert {"PauseToken.cs", "AuthToken.ts", "api_token.json"} <= set(files)
    (repo / "api_token.json").write_bytes(b"ghp_" + b"x" * 36)
    git(repo, "commit", "-am", "update")
    with pytest.raises(ValueError, match="凭据"):
        gh.pre_push(repo, git(repo, "rev-parse", "HEAD"), ("api_token.json",))
