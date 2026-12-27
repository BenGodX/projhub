import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.platform import fs
from app.platform.credentials import read_env
from app.platform.fs import validate_root as validate_root

PACKAGE = Path(__file__).resolve().parent
SOURCE = PACKAGE.parent
BASE = (
    Path(
        os.environ.get("PROJHUB_HOME")
        or (SOURCE if (SOURCE / "pyproject.toml").is_file() else Path.home() / ".projhub")
    )
    .expanduser()
    .absolute()
)
DEFAULTS = dict(clean_mb=100, idle_days=30, cold_mb=300, git_mb=100, toolchain_mb=2048)


@dataclass(frozen=True)
class Settings:
    roots: dict[str, Path]
    mount: Path | None
    uuid: str
    archive_base: Path
    toolchains: dict[str, Path]
    thresholds: dict[str, int]
    ignore_dirs: set[str]
    max_depth: int
    db: Path
    port: int = 8788
    interval_hours: float = 6
    github_check: bool = False
    archive_label: str = "外置归档盘"
    volume_label: str = ""
    secret_ignore_paths: tuple[str, ...] = ()
    needs_setup: bool = False


def load_settings(base=BASE):
    base = fs.assert_safe(Path(base).absolute())
    filename = base / "config.yaml"
    missing = not os.path.lexists(filename)
    cfg = {}
    if not missing:
        with fs.open_file(filename, "rb") as stream:
            cfg = yaml.safe_load(stream) or {}
    if not isinstance(cfg, dict):
        raise ValueError("config.yaml 应为 YAML 键值配置")
    env = read_env(base)
    roots = cfg.get("roots", {})
    if not isinstance(roots, dict):
        raise ValueError("roots 需按分组填写项目目录")
    for name in roots:
        fs.relative(name)
    archive = cfg.get("archive") or {}
    if not isinstance(archive, dict):
        raise ValueError("archive 应为字典或 null")
    mount = None
    uuid = str(archive.get("uuid") or archive.get("serial") or "").strip()
    vol_label = str(archive.get("volume_label") or "").strip()
    if archive:
        mount = Path(archive.get("mount") or "")
        valid = mount.is_absolute() and (
            mount == Path(mount.anchor) and len(mount.drive) == 2
            if fs.WIN
            else mount.parent == Path("/Volumes") and mount.name not in (".", "..")
        )
        if not valid or not (uuid or (fs.WIN and vol_label)):
            raise ValueError("请用 projhub init 核对归档卷挂载点和标识")
    sub = fs.relative(archive.get("base", "ProjHub"))
    port = int(os.getenv("PROJHUB_PORT") or env.get("PROJHUB_PORT") or 8788)
    interval = float(os.getenv("PROJHUB_INTERVAL_HOURS") or env.get("PROJHUB_INTERVAL_HOURS") or 6)
    depth = int(cfg.get("max_depth", 8))
    if not 1024 <= port <= 65535 or not 0.1 <= interval <= 720 or not 1 <= depth <= 64:
        raise ValueError("请核对端口、巡检周期和扫描深度")
    thresholds = DEFAULTS | cfg.get("thresholds", {})
    if any(type(value) is not int or value <= 0 for value in thresholds.values()):
        raise ValueError("阈值应为正整数")
    ignores = cfg.get("secret_ignore_paths", [])
    if not isinstance(ignores, list) or not all(isinstance(s, str) for s in ignores):
        raise ValueError("secret_ignore_paths 必须是路径列表")
    return Settings(
        roots={k: validate_root(Path(v)) for k, v in roots.items()},
        mount=mount,
        uuid=uuid,
        archive_base=sub,
        toolchains={k: Path(v).expanduser() for k, v in (cfg.get("toolchains") or {}).items()},
        thresholds=thresholds,
        ignore_dirs=set(cfg.get("ignore_dirs", [])),
        max_depth=depth,
        db=base / "data/projhub.db",
        port=port,
        interval_hours=interval,
        github_check=(os.getenv("PROJHUB_GITHUB_CHECK") or env.get("PROJHUB_GITHUB_CHECK") or "0")
        == "1",
        archive_label=str(archive.get("label") or "外置归档盘"),
        volume_label=vol_label,
        secret_ignore_paths=tuple(ignores),
        needs_setup=missing,
    )
