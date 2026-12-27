import os
import subprocess
from dataclasses import replace

import pytest

from app.config import load_settings
from app.scanners.discovery import scan_projects
from app.scanners.secret_guard import sensitive_name


def _scan(root):
    return scan_projects(replace(load_settings(), roots={"demo": root}))


def _git(path, *args):
    subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", "-C", str(path), *args],
        capture_output=True,
        check=True,
    )


def test_nested_and_ignored_risks(tmp_path):
    parent = tmp_path / "parent"
    child = parent / "sub"
    child.mkdir(parents=True)
    for path in [parent, child]:
        _git(path, "init", "-b", "main")
    (child / ".gitignore").write_text(".env\n")
    (child / ".env").write_text("omitted")
    (child / "main.py").write_text("x = 1")
    _git(child, "add", "main.py", ".gitignore")
    _git(child, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-m", "init")
    (child / "main.py").write_text("x = 2")
    (child / "deploy.key").write_text("private")
    _git(child, "remote", "add", "origin", "https://user:EXAMPLE@github.com/demo/project.git")
    (parent / "source").write_bytes(b"abc")
    if os.name != "nt":
        (parent / "symlink").symlink_to(child)
        (parent / "other").symlink_to(tmp_path)
    first, second = _scan(tmp_path)
    assert first["source_est_bytes"] == 3
    assert second["parent_path"] == str(parent)
    assert second["is_nested_git"] and second["git_branch"] == "main"
    assert second["secret_files"] == ["deploy.key"]
    assert second["git_dirty_count"] == 1 and second["git_untracked_count"] == 1
    assert second["github_repo_full_name"] == "demo/project" and "EXAMPLE" not in str(second)
    assert second["git_head"] and second["last_commit_at"]


def test_build_and_large_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "render.py").write_bytes(b"abc")
    (tmp_path / "frames_v2" / "build").mkdir(parents=True)
    (tmp_path / "frames_v2" / "build" / "asset.png").write_bytes(b"1234")
    with (tmp_path / "result.mp4").open("wb") as f:
        f.truncate(101 << 20)
    (tmp_path / "settings.yaml").write_text("value: ghp_" + "X" * 36)
    (project,) = _scan(tmp_path)
    assert project["secret_files"] == ["settings.yaml"]
    assert not project["has_git"] and project["project_type"] == "python"
    assert project["cleanable_bytes"] == 4 and len(project["cleanable_items"]) == 1
    assert project["large_file_count"] == project["over_github_limit_count"] == 1
    assert project["artifact_bytes"] == 101 << 20
    assert project["total_bytes"] == project["source_est_bytes"] + project["artifact_bytes"] + 4


@pytest.mark.parametrize(
    "name",
    [
        ".env.local",
        "private.PEM",
        "x.p12",
        "demo.keystore",
        "id_rsa_test",
        "src/credentials.yml",
        "access-token",
    ],
)
def test_risk_names(name):
    assert sensitive_name(name)
    assert not sensitive_name(".env.example")


def test_source_name_and_contents(tmp_path):
    (tmp_path / "pyproject.toml").touch()
    module = tmp_path / "secret_guard.py"
    module.write_text("print('hello')")
    (tmp_path / "PauseToken.cs").write_text("class PauseToken {}")
    (tmp_path / "AuthToken.ts").write_text("type AuthToken = string")
    assert not _scan(tmp_path)[0]["secret_files"]
    module.write_bytes(b"ghp_" + b"x" * 36)
    (tmp_path / "PauseToken.cs").write_bytes(b"api_key" + b" = examplevalue")
    assert _scan(tmp_path)[0]["secret_files"] == ["PauseToken.cs", "secret_guard.py"]


def test_new_candidates_and_ignores(tmp_path):
    (tmp_path / "Cargo.toml").touch()
    for d in ("target", ".ruff_cache", ".tox"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "sample").write_bytes(b"xx")
    for ext in ("msi", "dmg", "pkg", "exe"):
        (tmp_path / ("setup." + ext)).write_bytes(b"x")
    (tmp_path / "prod_token.json").write_bytes(b"{}")
    cfg = replace(load_settings(), roots={"demo": tmp_path}, secret_ignore_paths=("prod_token.json",))
    p = scan_projects(cfg)[0]
    assert not p["secret_files"] and p["cleanable_bytes"] == 10
    assert (
        len(
            [
                i
                for i in p["cleanable_items"]
                if i["category"] == "installer" and i["risk_level"] == "confirm"
            ]
        )
        == 4
    )
    (tmp_path / "prod_token.json").write_bytes(b"ghp_" + b"A" * 36)
    assert scan_projects(cfg)[0]["secret_files"] == ["prod_token.json"]
