import os
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from app.config import load_settings
from app.platform import fs
from app.scanners import toolchain


def test_windows_roots():
    env = {"USERPROFILE": "C:/Users/Example", "APPDATA": "E:/Roaming", "LOCALAPPDATA": "E:/Local"}
    for path in (
        "C:/",
        "c:/windows/system32",
        "C:/Program Files/Tools",
        "C:/Program Files (x86)",
        "C:/programdata",
        "C:/Users/Example",
        "E:/Local",
        "E:/Roaming/Code",
    ):
        assert fs.windows_protected(path, env)
    assert not fs.windows_protected("C:/Users/Example/Projects", env)
    with pytest.raises(ValueError):
        fs.windows_segments("D:/Projects/code:file")
    for bad in ("../test", "D:/outside", "/etc", "x//y", "name:stream", r"abc\..\def"):
        with pytest.raises(ValueError):
            fs.relative(bad)


def test_pinned_writes(tmp_path):
    mount = tmp_path / "volume"
    mount.mkdir()
    with fs.pin_volume(mount):
        fs.mkdir(mount / "dir")
        with pytest.raises(ValueError):
            fs.mkdir(tmp_path / "elsewhere")
        mount.rename(tmp_path / "gone")
        mount.mkdir()
        with pytest.raises(ValueError):
            fs.open_file(mount / "bad", "xb")
        assert not list(mount.iterdir())


def test_missing_config_and_example(tmp_path, monkeypatch):
    cfg = load_settings(tmp_path)
    assert cfg.needs_setup and not cfg.roots and cfg.mount is None
    assert "可选" in toolchain.disk_status(cfg)["external_reason"]
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    content = yaml.safe_load(example.read_text(encoding="utf-8"))
    for remove in (False, True):
        if remove:
            content.pop("archive")
        (tmp_path / "config.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")
        cfg = load_settings(tmp_path)
        assert cfg.mount is None and not cfg.needs_setup
        assert cfg.archive_label == "外置归档盘"
    assert not replace(cfg, roots={}).roots


def test_tools(tmp_path, monkeypatch):
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder/sample").write_bytes(b"abc")
    if os.name != "nt":
        (tmp_path / "alias").symlink_to(tmp_path / "folder")
    assert toolchain.directory_bytes(tmp_path) == 3
    monkeypatch.setattr(toolchain.fs, "WIN", True)
    monkeypatch.setattr(toolchain.shutil, "which", lambda s: "docker.exe")

    def run(args, **kwargs):
        assert args == ["docker.exe", "system", "df", "--format", "{{json .}}"]
        return '{"Type":"Build Cache","Size":"2.5GB"}'

    monkeypatch.setattr(toolchain.subprocess, "check_output", run)
    assert toolchain.docker_cache()["bytes"] == 2500000000
