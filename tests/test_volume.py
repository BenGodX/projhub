import ctypes
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from app.platform import volume


class FakeWindows:
    def __init__(self, kind=3, readable=True):
        self.kind = kind
        self.readable = readable

    def GetDriveTypeW(self, root):
        assert root == "F:\\"
        return self.kind

    def GetVolumeInformationW(self, root, label, length, serial, *args):
        label.value = "Backups"
        ctypes.cast(serial, ctypes.POINTER(wintypes.DWORD))[0] = 0x0FAB102A
        return self.readable

    def GetLogicalDrives(self):
        return 1 << 5


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setenv("SystemDrive", "D:")
    api = FakeWindows()
    monkeypatch.setattr(volume, "_windows_api", lambda: api)
    monkeypatch.setattr(volume.fs, "is_link", lambda path: False)
    return api


def test_windows_identity(windows):
    assert volume._windows_identity(PureWindowsPath("f:/")) == {
        "mount": "F:\\",
        "uuid": "0FAB102A",
        "label": "Backups",
    }
    windows.kind = 2
    assert volume._windows_identity("F:/")["label"] == "Backups"
    windows.readable = False
    with pytest.raises(ValueError, match="序列号"):
        volume._windows_identity("F:/")


@pytest.mark.parametrize("root", ["D:/", "d:/", "F:", "F:/folder", "//server/share/", "F:/dir:stream"])
def test_no_system_drive_or_subfolder(windows, root):
    with pytest.raises(ValueError, match="系统盘"):
        volume._windows_identity(root)


@pytest.mark.parametrize("kind", [0, 1, 4, 5, 6])
def test_windows_reject_nonlocal_and_missing(windows, kind):
    windows.kind = kind
    with pytest.raises(ValueError, match="挂载"):
        volume._windows_identity("F:/")


def test_serial_and_label_checks(windows, tmp_path, monkeypatch):
    monkeypatch.setattr(volume, "sys", SimpleNamespace(platform="win32"))
    cfg = SimpleNamespace(mount=tmp_path, uuid="0fab-102a", volume_label="Backups")
    assert volume.detect_volumes()[0]["uuid"] == "0FAB102A"
    monkeypatch.setattr(volume, "_identity", lambda path: volume._windows_identity("F:/"))
    assert volume.volume_info(cfg)["label"] == "Backups"
    cfg.uuid = "ABCD-ABCD"
    with pytest.raises(ValueError, match="序列号"):
        volume.volume_info(cfg)
    cfg.uuid = ""
    assert volume.volume_info(cfg)["uuid"] == "0FAB102A"
    cfg.volume_label = "other"
    with pytest.raises(ValueError, match="卷标"):
        volume.volume_info(cfg)


def test_macos_rejects_boot_disk_dynamically(monkeypatch):
    fake = SimpleNamespace(parent=Path("/Volumes"), name="Sample")
    disk = {
        "MountPoint": str(fake),
        "ParentWholeDisk": "disk82",
        "Internal": False,
        "VolumeUUID": "UUID",
    }

    def inspect(path):
        return {"ParentWholeDisk": "disk82"} if path == Path("/") else disk

    monkeypatch.setattr(volume, "_mac_disk", inspect)
    monkeypatch.setattr(volume.fs, "is_link", lambda p: False)
    monkeypatch.setattr(volume.os.path, "ismount", lambda p: True)
    with pytest.raises(ValueError, match="设备"):
        volume._mac_identity(fake)
    disk.update(ParentWholeDisk="disk2", Internal=True)
    with pytest.raises(ValueError, match="设备"):
        volume._mac_identity(fake)
