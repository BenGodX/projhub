"""Git invocation shared by read-only checks, local commits and explicit HTTPS sync."""

import functools
import os
import shutil
import subprocess
from pathlib import Path, PurePath

SAFE_HOST_KEYS = {
    "core.autocrlf": frozenset({"true", "false", "input"}),
    "core.eol": frozenset({"lf", "crlf", "native"}),
    "core.longpaths": frozenset({"true", "false"}),
}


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


@functools.lru_cache(maxsize=4)
def _read_host_safe_config(
    executable: str, env_items: tuple[tuple[str, str], ...]
) -> tuple[tuple[str, str], ...]:
    env = dict(env_items)
    found: dict[str, str] = {}
    for scope in ("--system", "--global"):
        try:
            proc = subprocess.run(
                [executable, "config", scope, "--list", "-z"],
                capture_output=True,
                timeout=5,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        for entry in proc.stdout.split(b"\0"):
            if not entry:
                continue
            key_b, sep, val_b = entry.partition(b"\n")
            if not sep:
                continue
            key = key_b.decode("utf-8", "replace").strip().lower()
            val = val_b.decode("utf-8", "replace").strip().lower()
            allowed = SAFE_HOST_KEYS.get(key)
            if allowed and val in allowed:
                found[key] = val
    return tuple(sorted(found.items()))


def host_safe_config() -> dict[str, str]:
    """Read only safe, non-executable host Git settings (e.g. Windows core.autocrlf)."""
    try:
        executable = git_executable()
    except GitUnavailable:
        return {}
    keys = (
        "PATH",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "XDG_CONFIG_HOME",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "WINDIR",
        "TEMP",
        "TMP",
    )
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0")
    return dict(_read_host_safe_config(executable, tuple(sorted(env.items()))))


host_safe_config.cache_clear = _read_host_safe_config.cache_clear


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
