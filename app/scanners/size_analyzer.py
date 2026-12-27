"""Single pass logical file sizes. Buckets are mutually exclusive within a scan."""

import heapq
import os
from datetime import UTC, datetime
from pathlib import Path

from app.platform import fs

from .secret_guard import sensitive_name, suspected_token

MIB = 1024**2
CATEGORIES = {
    **dict.fromkeys(("build", "target", ".dart_tool", "bin", "obj", ".next", "dist"), "build_artifact"),
    **dict.fromkeys(
        ("node_modules", ".gradle", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"),
        "package_cache",
    ),
    **dict.fromkeys(("frames", "frames_v2"), "render_frames"),
    **dict.fromkeys((".venv", "venv", ".tox"), "venv"),
}
TITLES = {
    "installer": "安装包，请确认无需保留",
    "package_cache": "依赖或运行缓存",
    "render_frames": "渲染中间帧，先确认已有成片",
    "build_artifact": "构建产物，可能含发布文件",
    "venv": "虚拟环境，确认可重建",
}
RELEASES = (
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".apk",
    ".aab",
    ".dmg",
    ".pkg",
    ".zip",
    ".tar.gz",
    ".ipa",
    ".exe",
    ".msi",
    ".blend",
    ".wav",
    ".mp3",
    ".7z",
)
TOKEN_CANDIDATES = (
    ".env",
    ".yaml",
    ".yml",
    ".json",
    ".conf",
    ".ini",
    ".toml",
    ".properties",
    ".sh",
    ".py",
    ".js",
    ".ts",
    ".xml",
    ".cs",
    ".java",
    ".go",
    ".kt",
    ".rs",
    ".swift",
    ".c",
    ".cpp",
    ".h",
    ".dart",
    ".md",
    ".txt",
    ".tsx",
    ".jsx",
)


def candidate(name, project_type):
    if name in {"bin", "obj"} and project_type not in {"dotnet", "mixed"}:
        return None
    return CATEGORIES.get(name)


def _item(relative, category):
    risk = (
        "safe"
        if os.path.basename(relative) in {"__pycache__", ".pytest_cache", ".mypy_cache"}
        else "confirm"
    )
    return dict(
        rel_path=relative, category=category, bytes=0, risk_level=risk, description=TITLES[category]
    )


def analyze(project, children, ignore_paths=()):
    root = project["path"]
    device = os.stat(root).st_dev
    total = git = artifacts = large = over = 0
    latest = 0
    items = []
    top = []
    risks = []

    def error():
        if not project["errors"]:
            project["errors"].append("有目录或文件无法读取，空间统计可能不完整")

    def visit(path, prefix="", in_git=False, item=None):
        nonlocal total, git, artifacts, latest, large, over
        try:
            with os.scandir(path) as listing:
                for entry in listing:
                    try:
                        if (
                            entry.name == ".projhub-trash"
                            or entry.is_symlink()
                            or (fs.WIN and fs.is_junction(entry.path))
                            or entry.path in children
                        ):
                            continue
                        name = entry.name
                        rel = prefix + name
                        meta = in_git or name == ".git"
                        if entry.is_dir(follow_symlinks=False):
                            if os.stat(entry.path, follow_symlinks=False).st_dev != device:
                                error()
                                continue
                            child = item
                            if (
                                not meta
                                and child is None
                                and (cat := candidate(name, project["project_type"]))
                            ):
                                child = _item(rel, cat)
                                items.append(child)
                            visit(entry.path, rel + "/", meta, child)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        size = st.st_size
                        total += size
                        if meta:
                            git += size
                            continue
                        if size > 50 * MIB:
                            large += 1
                            over += size > 100 * MIB
                            if len(top) < 20:
                                heapq.heappush(top, (size, rel))
                            elif size > top[0][0]:
                                heapq.heapreplace(top, (size, rel))
                        if item is not None:
                            item["bytes"] += size
                            continue
                        latest = max(latest, st.st_mtime)
                        ext = name.lower()
                        if ext.endswith((".dmg", ".exe", ".msi", ".pkg")):
                            items.append({**_item(rel, "installer"), "bytes": size})
                        elif ext.endswith(RELEASES) or prefix.startswith(("out/", "releases/")):
                            artifacts += size
                        if sensitive_name(rel, ignore_paths, Path(root)):
                            risks.append(rel)
                        elif size and ext.endswith(TOKEN_CANDIDATES):
                            with fs.open_file(Path(entry.path), "rb") as f:
                                tail = b""
                                while chunk := f.read(131072):
                                    if suspected_token(tail + chunk):
                                        risks.append(rel)
                                        break
                                    tail = chunk[-256:]
                    except (OSError, ValueError):
                        error()
        except OSError:
            error()

    visit(root)
    clean = sum(item["bytes"] for item in items)
    project.update(
        total_bytes=total,
        git_dir_bytes=git,
        artifact_bytes=artifacts,
        cleanable_bytes=clean,
        source_est_bytes=total - git - artifacts - clean,
        cleanable_items=sorted((item for item in items if item["bytes"]), key=lambda i: -i["bytes"]),
        large_file_count=large,
        over_github_limit_count=over,
        large_files=[dict(rel_path=p, bytes=n) for n, p in sorted(top, reverse=True)],
        secret_files=sorted(risks),
        last_modified_at=datetime.fromtimestamp(latest or os.stat(root).st_mtime, UTC).isoformat(
            timespec="seconds"
        ),
    )
