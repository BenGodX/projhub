import os
import subprocess
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

import app.scanners.git_inspector as gi
from app.platform import git_runtime as gr
from app.scanners.git_inspector import inspect_git


def test_missing_git(tmp_path, monkeypatch):
    monkeypatch.setattr(gr.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="安装 Git"):
        gr.git_command("status")
    project = dict(path=str(tmp_path), has_git=True, errors=[])
    inspect_git(project, [tmp_path])
    assert "安装 Git" in project["errors"][0]


def test_windows_paths_and_environment(monkeypatch):
    win = PureWindowsPath("D:/Test Data/代码")
    gr.check_path_parts(win)
    with pytest.raises(ValueError, match="NTFS"):
        gr.check_path_parts(win / "a.txt:stream")
    settings = dict(
        SYSTEMROOT="C:/Windows",
        SYSTEMDRIVE="C:",
        COMSPEC="cmd.exe",
        TMP="C:/Temp",
        TEMP="C:/Temp",
        PATH="C:/Program Files/Git/cmd",
    )
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "5")
    monkeypatch.setenv("GITHUB_TOKEN", "example")
    env = gr.git_environment(win, windows=True)
    assert settings.items() <= env.items()
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_DIR"] == "D:/Test Data/代码/.git"
    assert "GITHUB_TOKEN" not in env and "GIT_CONFIG_COUNT" not in env
    monkeypatch.setattr(
        gr.shutil, "which", lambda name: "C:/Program Files/Git/cmd/git.exe" if name == "git" else None
    )
    assert gr.git_command("status")[0].endswith("git.exe")


def test_windows_askpass(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJHUB_ASKPASS_TOKEN", "fixture_only_value")
    ask = gr.write_askpass(tmp_path, windows=True)
    assert ask.name == "askpass.cmd"
    raw = ask.read_bytes()
    assert b"%PROJHUB_ASKPASS_TOKEN%" in raw and b"x-access-token" in raw
    assert b"fixture_only_value" not in raw and b"\r\n" in raw


def test_shell_askpass(tmp_path):
    ask = gr.write_askpass(tmp_path, windows=False)
    assert ask.name == "askpass.sh"
    assert b"$PROJHUB_ASKPASS_TOKEN" in ask.read_bytes()
    if os.name != "nt":
        assert ask.stat().st_mode & 0o777 == 0o700


def test_host_safe_config_allowlist_and_crlf(tmp_path, monkeypatch):
    gr.host_safe_config.cache_clear()

    def fake_run(cmd, **kwargs):
        scope = cmd[2]
        if scope == "--system":
            out = (
                b"core.autocrlf\ntrue\0"
                b"core.eol\ncrlf\0"
                b"core.hooksPath\n/bad/hooks\0"
                b"credential.helper\nmanager\0"
                b"filter.x.clean\nrm -rf /\0"
            )
        else:
            out = b"core.eol\nlf\0core.longpaths\ntrue\0core.autocrlf\nbogus\0"
        return SimpleNamespace(returncode=0, stdout=out)

    with monkeypatch.context() as m:
        m.setattr(gr.subprocess, "run", fake_run)
        cfg = gr.host_safe_config()
    assert cfg == {"core.autocrlf": "true", "core.eol": "lf", "core.longpaths": "true"}
    gr.host_safe_config.cache_clear()

    repo = tmp_path / "crlf_repo"
    repo.mkdir()
    git = gr.git_executable()
    env = gr.git_environment(repo)
    subprocess.run([git, "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run(
        [git, "config", "--local", "core.autocrlf", "true"], cwd=repo, env=env, check=True
    )
    (repo / "file.txt").write_bytes(b"a\r\n")
    subprocess.run([git, "add", "file.txt"], cwd=repo, env=env, check=True)
    subprocess.run(
        [git, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-m", "init"],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
    )
    subprocess.run([git, "config", "--local", "--unset", "core.autocrlf"], cwd=repo, env=env, check=True)

    monkeypatch.setattr(gi, "host_safe_config", lambda: {"core.autocrlf": "true"})
    project = dict(path=str(repo), has_git=True, errors=[], secret_files=[])
    inspect_git(project, [tmp_path])
    assert project["git_dirty_count"] == 0

    subprocess.run(
        [git, "config", "--local", "core.autocrlf", "false"], cwd=repo, env=env, check=True
    )
    project_local = dict(path=str(repo), has_git=True, errors=[], secret_files=[])
    inspect_git(project_local, [tmp_path])
    assert project_local["git_dirty_count"] == 1
