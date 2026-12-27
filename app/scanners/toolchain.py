"""Local observations. Never follow an SDK alias or the configured Docker context."""

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

from app.platform import fs
from app.platform.volume import volume_info


def disk_status(cfg):
    disk = shutil.disk_usage(Path.home())
    try:
        swap = psutil.swap_memory().used
    except (OSError, RuntimeError):
        swap = None
    try:
        volume_info(cfg)
        free = shutil.disk_usage(cfg.mount).free
        reason = ""
    except (ValueError, OSError) as e:
        free = None
        reason = str(e)
    return dict(
        ssd_total_bytes=disk.total,
        ssd_used_bytes=disk.used,
        ssd_free_bytes=disk.free,
        vm_swap_bytes=swap,
        external_mounted=free is not None,
        external_free_bytes=free,
        external_reason=reason,
    )


def docker_cache():
    entry = dict(
        name="Docker Build Cache",
        path="Docker Desktop",
        exists=False,
        bytes=0,
        advice="未连接本机 Docker 引擎",
    )
    cli = shutil.which("docker")
    if not cli and not fs.WIN:
        local = Path.home() / ".docker/bin/docker"
        if local.is_file():
            cli = str(local)
    if not cli:
        return entry
    args = [cli]
    if not fs.WIN:
        socket = Path.home() / ".docker/run/docker.sock"
        if not socket.is_socket():
            socket = Path("/var/run/docker.sock")
        if not socket.is_socket():
            return entry
        args += ["-H", f"unix://{socket}"]
    try:
        output = subprocess.check_output(
            [*args, "system", "df", "--format", "{{json .}}"],
            stderr=subprocess.DEVNULL,
            timeout=4,
            text=True,
            encoding="utf-8",
            env={k: v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "GITHUB_"))},
        )
        for line in output.splitlines():
            obj = json.loads(line)
            if obj["Type"].lower() == "build cache":
                match = re.fullmatch(r"([\d.]+)\s*([KMGT]?)B", obj["Size"], re.I)
                if match:
                    entry.update(
                        bytes=int(float(match[1]) * 1000 ** " KMGT".index(match[2].upper() or " ")),
                        exists=True,
                        advice="运行 docker system df -v 核对各项构建缓存及使用情况。",
                    )
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        entry["advice"] = "未能读取本机缓存，可手动运行 docker system df -v 核对。"
    return entry


def directory_bytes(path):
    total = 0
    pending = [path]
    device = path.stat().st_dev
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink() or (fs.WIN and fs.is_junction(entry.path)):
                    continue
                st = os.stat(entry.path, follow_symlinks=False)
                if st.st_dev != device:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    total += st.st_size
    return total


def inspect_toolchain(pair):
    name, path = pair
    row = dict(name=name, path=str(path), exists=False, bytes=0, advice="路径不存在")
    home = Path.home()
    if (
        not path.is_relative_to(home)
        or path
        in (
            home,
            home / "Library",
            home / "Documents",
            home / "AppData",
            home / "AppData/Local",
            home / "AppData/Roaming",
        )
        or (path.is_relative_to(home / "Library") and path != home / "Library/Android/sdk")
        or path != path.resolve()
    ):
        row["advice"] = "跳过非白名单路径或符号链接"
        return row
    if not path.is_dir():
        return row
    try:
        fs.assert_safe(path, must_exist=True)
        size = directory_bytes(path)
        advice = "检查依赖和最近使用时间，再决定是否迁移。"
        if (path / "android-sdk").is_dir() or "SDK" in name:
            advice = "核对 ANDROID_HOME 与项目 local.properties，优先复用现有 SDK。"
        elif "NuGet" in name:
            advice = "用 dotnet nuget locals all --list 核实包缓存位置。"
        elif "Gradle" in name:
            advice = "核对 GRADLE_USER_HOME，合并重复的 Gradle 缓存。"
        elif "AVD" in name:
            advice = "用 avdmanager list avd 核对闲置模拟器。"
        row.update(exists=True, bytes=size, advice=advice)
    except (OSError, ValueError, subprocess.SubprocessError):
        row["advice"] = "统计不完整，请检查权限或稍后重试"
    return row


def inspect_tools(cfg):
    with ThreadPoolExecutor(max_workers=5) as pool:
        docker = pool.submit(docker_cache)
        rows = list(pool.map(inspect_toolchain, cfg.toolchains.items()))
        return rows + [docker.result()]
