"""Validate removable storage identities without creating a mount directory."""

import ctypes
import os
import plistlib
import re
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path, PureWindowsPath

from app.platform import fs


def _mac_disk(mount):
    raw = subprocess.check_output(
        ["/usr/sbin/diskutil", "info", "-plist", str(mount)],
        stderr=subprocess.DEVNULL,
        timeout=5,
    )
    info = plistlib.loads(raw)
    if not isinstance(info, dict):
        raise ValueError("无法读取磁盘信息")
    return info


def _mac_identity(mount):
    if mount.parent != Path("/Volumes") or fs.is_link(mount) or not os.path.ismount(mount):
        raise ValueError("外置盘未挂载")
    root = _mac_disk(Path("/"))
    disk = _mac_disk(mount)
    boot = root.get("ParentWholeDisk", "")
    device = disk.get("ParentWholeDisk", "")
    uid = disk.get("VolumeUUID", "")
    if (
        not uid
        or not isinstance(uid, str)
        or not re.fullmatch(r"disk[0-9]+", boot)
        or not re.fullmatch(r"disk[0-9]+", device)
        or device == boot
        or disk.get("Internal") is not False
        or disk.get("MountPoint") != str(mount)
        or mount.stat().st_dev in (mount.parent.stat().st_dev, Path("/").stat().st_dev)
    ):
        raise ValueError("外置卷 UUID、挂载点或设备不匹配")
    return dict(mount=str(mount), uuid=uid.upper(), label=disk.get("VolumeName") or mount.name)


def _windows_api():
    # Only access WinDLL on Windows. Explicit types avoid pointer truncation on Win64.
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    dword_ptr = ctypes.POINTER(wintypes.DWORD)
    api.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    api.GetDriveTypeW.restype = wintypes.UINT
    api.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        dword_ptr,
        dword_ptr,
        dword_ptr,
        wintypes.LPWSTR,
        wintypes.DWORD,
    )
    api.GetVolumeInformationW.restype = wintypes.BOOL
    api.GetLogicalDrives.restype = wintypes.DWORD
    api.GetLogicalDrives.argtypes = ()
    return api


def _windows_identity(mount):
    path = PureWindowsPath(mount)
    system = (
        os.environ.get("SystemDrive")
        or PureWindowsPath(os.environ.get("SystemRoot", r"C:\Windows")).drive
    )
    if (
        not re.fullmatch(r"[A-Za-z]:", path.drive)
        or not path.is_absolute()
        or len(path.parts) != 1
        or path.drive.upper() == system.upper().rstrip("/\\")
    ):
        raise ValueError("归档盘必须是非系统盘的盘符根目录")
    root = path.anchor.upper()
    api = _windows_api()
    # USB disks may be reported as either removable or fixed drives.
    if api.GetDriveTypeW(root) not in (2, 3):
        raise ValueError("外置盘未挂载或不是本地磁盘")
    label = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    if not api.GetVolumeInformationW(root, label, len(label), ctypes.byref(serial), None, None, None, 0):
        raise ValueError("无法读取归档卷序列号")
    if fs.is_link(Path(root)):
        raise ValueError("不能使用链接或目录联接作为归档盘")
    return dict(mount=root, uuid=f"{serial.value:08X}", label=label.value)


def _identity(mount):
    try:
        if sys.platform == "win32":
            return _windows_identity(mount)
        if sys.platform == "darwin":
            return _mac_identity(mount)
        raise ValueError("当前系统不支持外置卷核验")
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, TypeError) as exc:
        raise ValueError("无法核实外置卷身份") from exc


def volume_info(cfg):
    if cfg.mount is None:
        raise ValueError("未配置外置归档盘（可选）")
    if not cfg.mount.is_dir():
        raise ValueError("外置盘未挂载")
    info = _identity(cfg.mount)
    expected = str(cfg.uuid or "").strip().upper()
    if sys.platform == "win32":
        expected = expected.removeprefix("0X").replace("-", "")
        if not expected:
            label = getattr(cfg, "volume_label", "")
            if not label or info["label"].casefold() != label.casefold():
                raise ValueError("外置卷标不匹配")
            return info
    if not expected or info["uuid"] != expected:
        raise ValueError("外置卷 UUID 或序列号不匹配")
    return info


def detect_volumes():
    """Only return eligible candidates. The user still chooses the archive volume."""
    try:
        if sys.platform == "win32":
            mask = _windows_api().GetLogicalDrives()
            candidates = [PureWindowsPath(f"{chr(65 + i)}:/") for i in range(26) if mask & (1 << i)]
        elif sys.platform == "darwin":
            candidates = list(Path("/Volumes").iterdir())
        else:
            return []
    except OSError:
        return []
    results = []
    for mount in sorted(candidates):
        try:
            results.append(_identity(mount))
        except ValueError:
            continue
    return results
