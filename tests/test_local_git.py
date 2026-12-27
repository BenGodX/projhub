import os
import subprocess
from dataclasses import replace

import pytest

from app.config import load_settings
from app.engines.local_git import LIMIT, check_repo, execute_git, plan_git
from app.platform.git_runtime import git_command, git_environment


@pytest.fixture
def sample(tmp_path):
    cfg = replace(load_settings(), roots={"sample": tmp_path}, db=tmp_path / "data" / "db")
    source = tmp_path / "demo"
    source.mkdir()
    (source / "app.py").write_text("print('hello')\n")
    p = dict(
        path=str(source),
        name="demo",
        root_group="sample",
        has_git=False,
        project_type="python",
        lifecycle_status="active",
    )
    return cfg, p, source


def git(src, *args):
    return subprocess.check_output(
        git_command("-C", str(src), *args),
        env=git_environment(),
    )


def approve(cfg, p, kind, **kwargs):
    plan = plan_git(cfg, p, kind=kind, **kwargs)
    return execute_git(cfg, p, plan, lambda msg: None, kind=kind, **kwargs)


def test_init_and_commit(sample):
    cfg, p, src = sample
    (src / ".env").write_text("not tracked")
    (src / ".venv").mkdir()
    (src / ".venv" / "ignore").write_text("dependency")
    plan = plan_git(cfg, p, kind="git/init")
    assert not (src / ".git").exists() and not (src / ".gitignore").exists()
    assert plan["files"] == [".gitignore", "app.py"]
    assert plan["author"] == "ProjHub Local <projhub@localhost>"
    assert "+print(" in plan["diff"]
    assert plan == plan_git(cfg, p, kind="git/init")
    one = approve(cfg, p, "git/init")
    p["has_git"] = True
    assert git(src, "status", "--porcelain") == b""
    assert git(src, "ls-files").splitlines() == [b".gitignore", b"app.py"]
    with pytest.raises(ValueError, match="没有可提交"):
        plan_git(cfg, p, kind="git/commit", message="empty")
    (src / "new file.md").write_text("intro")
    (src / "app.py").write_text("print('update')\n")
    plan = plan_git(cfg, p, kind="git/commit", message="add docs")
    assert "-print(" in plan["diff"] and "+print(" in plan["diff"]
    assert git(src, "diff", "--cached") == b""
    two = approve(
        cfg, p, "git/commit", message="add docs", author_name="开发者", author_email="dev@example.test"
    )
    assert (
        two["commit"] != one["commit"]
        and git(src, "rev-parse", "HEAD^").decode().strip() == one["commit"]
    )
    assert git(src, "log", "-1", "--format=%an").decode().strip() == "开发者"
    (src / "app.py").unlink()
    approve(cfg, p, "git/commit", message="remove")
    assert git(src, "status", "--porcelain") == b""


def test_ignore_append(sample):
    cfg, p, src = sample
    (src / ".gitignore").write_text("custom")
    approve(cfg, p, "git/ignore")
    assert (src / ".gitignore").read_text().startswith("custom\n# ProjHub")
    assert not (src / ".git").exists()
    with pytest.raises(ValueError, match="已包含"):
        plan_git(cfg, p, kind="git/ignore")


def test_sensitive_and_large(sample):
    cfg, p, src = sample
    (src / ".gitignore").write_text("custom\n")
    (src / ".env").write_text("not included in a plan")
    with pytest.raises(ValueError, match="敏感"):
        plan_git(cfg, p, kind="git/init")
    (src / ".env").unlink()
    (src / "app.py").write_text("api_key" + ' = "example-value-123"')
    with pytest.raises(ValueError, match="密钥"):
        plan_git(cfg, p, kind="git/init")
    with (src / "app.py").open("wb") as f:
        f.truncate(LIMIT)
    with pytest.raises(ValueError, match="95 MiB"):
        plan_git(cfg, p, kind="git/init")


def test_nested_symlink_and_changed(sample):
    cfg, p, src = sample
    plan = plan_git(cfg, p, kind="git/init")
    (src / "app.py").write_text("changed")
    with pytest.raises(ValueError, match="变化"):
        execute_git(cfg, p, plan, print, kind="git/init")
    assert not (src / ".git").exists()
    try:
        (src / "link").symlink_to(src.parent, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", "mklink", "/J", str(src / "link"), str(src.parent)],
            check=True,
        )

    with pytest.raises(ValueError):
        plan_git(cfg, p, kind="git/init")
    if (src / "link").is_junction():
        (src / "link").rmdir()
    else:
        (src / "link").unlink()
    (src / "sub" / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="嵌套"):
        plan_git(cfg, p, kind="git/init")


def test_preexisting_staging_and_hook(sample):
    cfg, p, src = sample
    approve(cfg, p, "git/init")
    p["has_git"] = True
    (src / "app.py").write_text("changed")
    git(src, "add", "app.py")
    before = (src / ".git/index").read_bytes()
    with pytest.raises(ValueError, match="暂存区"):
        plan_git(cfg, p, kind="git/commit", message="staged")
    assert before == (src / ".git/index").read_bytes()
    git(src, "restore", "--staged", "app.py")
    hooks = src / ".git/hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "reference-transaction"
    hook.write_bytes(b"#!/bin/sh\ntouch unexpected\n")
    os.chmod(hook, 0o700)
    approve(cfg, p, "git/commit", message="approved")
    assert not (src / "unexpected").exists()


@pytest.mark.parametrize(
    "key",
    [
        "core.worktree",
        "core.hooksPath",
        "filter.a.clean",
        "include.path",
        "credential.helper",
        "url.example.insteadOf",
    ],
)
def test_unsafe_config(sample, key):
    cfg, p, src = sample
    git(src, "init", "-q", "-b", "main")
    git(src, "config", key, "/external")
    with pytest.raises(ValueError, match="配置"):
        check_repo(src)


def test_redacted_diff(sample):
    cfg, p, src = sample
    (src / "app.py").write_text("config.password = get_local_value()\n")
    plan = plan_git(cfg, p, kind="git/init")
    assert "get_local_value" not in plan["diff"] and "敏感行已隐藏" in plan["diff"]


def test_source_not_ignored_and_soft_rule(sample):
    cfg, p, src = sample
    (src / "PauseToken.cs").write_text("public class PauseToken {}")
    (src / "AuthToken.ts").write_text("export type AuthToken = string")
    (src / "api_token.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="敏感"):
        plan_git(cfg, p, kind="git/init")
    cfg = replace(cfg, secret_ignore_paths=("api_token.json",))
    plan = plan_git(cfg, p, kind="git/init")
    assert {"PauseToken.cs", "AuthToken.ts", "api_token.json"} <= set(plan["files"])
    (src / "api_token.json").write_bytes(b"ghp_" + b"x" * 36)
    with pytest.raises(ValueError, match="密钥"):
        plan_git(cfg, p, kind="git/init")
