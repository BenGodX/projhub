"""Git invocation shared by read-only checks, local commits and explicit HTTPS sync."""

import os
import shutil
from pathlib import Path, PurePath


class GitUnavailable(ValueError):
    """The host has no usable Git executable."""


def git_executable():
    executable = shutil.which("git")
    if not executable:
        raise GitUnavailable("未找到 Git，请先安装 Git 并确认 PATH 中可找到 git。")
    return executable


def git_environment(worktree: Path | None = None, *, https=False, windows=None):
    """Preserve required runtime paths without inheriting arbitrary GIT_* or credential values."""
    if windows is None:
        windows = os.name == "nt"
    keys = ("PATH", "TEMP", "TMP", "TMPDIR")
    if windows:
        keys += ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "WINDIR")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update(
        LC_ALL="C",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ATTR_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL="https" if https else "",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
    )
    if worktree is not None:
        env.update(GIT_DIR=(worktree / ".git").as_posix(), GIT_WORK_TREE=worktree.as_posix())
    return env


def git_command(*args):
    return [
        git_executable(),
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "gc.auto=0",
        "-c",
        "maintenance.auto=false",
        "-c",
        "commit.gpgsign=false",
        *args,
    ]


def check_path_parts(path: PurePath):
    """A colon in a drive anchor is valid. A colon in any segment is not."""
    parts = path.parts[1:] if path.anchor else path.parts
    if any(":" in item for item in parts):
        raise ValueError("路径段含有冒号，不支持 NTFS 备用数据流")


def write_askpass(folder: Path, *, windows=None):
    """Only the child environment contains the secret. The script has no secret literal."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        script = folder / "askpass.cmd"
        content = """@echo off
setlocal DisableDelayedExpansion
set "question=%~1"
if /I "%question:~0,8%"=="Username" (
  echo x-access-token
  exit /b 0
)
if /I "%question:~0,8%"=="Password" (
  echo %PROJHUB_ASKPASS_TOKEN%
  exit /b 0
)
exit /b 1
"""
        script.write_text(content, encoding="ascii", newline="\r\n")
    else:
        script = folder / "askpass.sh"
        script.write_text(
            """#!/bin/sh
case "$1" in
  Username*) printf '%s\\n' 'x-access-token' ;;
  Password*) printf '%s\\n' "$PROJHUB_ASKPASS_TOKEN" ;;
  *) exit 1 ;;
esac
""",
            encoding="ascii",
            newline="\n",
        )
        script.chmod(0o700)
    return script
