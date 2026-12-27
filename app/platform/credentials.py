"""Read native keyring credentials with a restricted local fallback."""

import io
import os
import stat
import warnings
from pathlib import Path

import keyring
from dotenv import dotenv_values
from keyring.errors import KeyringError

from app.platform import fs

SERVICE = "projhub-github-pat"
ACCOUNT = "github"


def read_env(base: Path, *, strict=False, windows=None) -> dict:
    if windows is None:
        windows = os.name == "nt"
    env = base / ".env"
    if not os.path.lexists(env):
        return {}
    try:
        if fs.is_link(env) or not env.is_file():
            raise ValueError(".env 必须是常规文件，禁止链接或重解析点")
        with fs.open_file(env, "rb") as handle:
            meta = os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                raise ValueError(".env 必须是独立常规文件")
            if not windows and (not fs.owned(env) or stat.S_IMODE(meta.st_mode) != 0o600):
                raise ValueError(".env 必须为本人所有且权限为 0600")
            with io.TextIOWrapper(handle, encoding="utf-8-sig") as stream:
                values = dict(dotenv_values(stream=stream, interpolate=False))
        if windows and values.get("GITHUB_TOKEN"):
            warnings.warn(
                "建议将 GitHub 凭据存入 Windows 凭据管理器，并核查 .env 的访问权限。",
                UserWarning,
                stacklevel=2,
            )
        return values
    except (ValueError, OSError):
        if strict:
            raise
        return {}


def read_token(base: Path | None = None) -> str:
    if base is None:
        from app.config import BASE

        base = BASE
    try:
        value = keyring.get_password(SERVICE, ACCOUNT)
    except (KeyringError, OSError, RuntimeError):
        value = None
    if value and value.strip():
        return value.strip()
    value = read_env(base, strict=True).get("GITHUB_TOKEN")
    if value and value.strip():
        return value.strip()
    raise ValueError(
        f"请在系统凭据管理器添加 {SERVICE}（账户 {ACCOUNT}），或配置 .env 中的 GITHUB_TOKEN"
    )
