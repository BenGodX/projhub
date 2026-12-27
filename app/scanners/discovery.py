"""Discover project boundaries first so nested repositories never count twice."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.db import now
from app.platform import fs

from .git_inspector import inspect_git
from .size_analyzer import CATEGORIES, analyze

MARKERS = {
    "python": ("pyproject.toml", "requirements.txt", "setup.py", "pipfile"),
    "flutter": ("pubspec.yaml",),
    "android": ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts", "gradlew"),
    "node": ("package.json",),
    "rust": ("cargo.toml",),
    "go": ("go.mod",),
}


def identify(names):
    lower = {name.lower() for name in names}
    types = {kind for kind, markers in MARKERS.items() if lower.intersection(markers)}
    if any(n.endswith((".sln", ".csproj", ".slnx", ".fsproj")) for n in lower):
        types.add("dotnet")
    if any(n.endswith(".blend") for n in lower):
        types.add("blender")
    if len(types) > 1:
        return "mixed"
    if types:
        return types.pop()
    if lower.intersection({"makefile", "src", "readme.md", ".git", "frames", "frames_v2"}):
        return "python" if any(n.endswith(".py") for n in lower) else "unknown"
    return None


def discover(cfg):
    found = {}
    excluded = (
        set(CATEGORIES)
        | set(cfg.ignore_dirs)
        | {".projhub-trash", ".git", "pylib", "site-packages", "vendor", "target", "Pods"}
    )

    def walk(path, group, depth, inside):
        try:
            if fs.is_link(path) or path.stat().st_dev != cfg.roots[group].stat().st_dev:
                return
            dirs = []
            names = []
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.is_symlink() or (fs.WIN and fs.is_junction(entry.path)):
                        continue
                    names.append(entry.name)
                    if entry.name not in excluded and entry.is_dir(follow_symlinks=False):
                        dirs.append(entry.name)
            has_git = ".git" in names
            kind = identify(names)
            if has_git or (kind and not inside):
                if kind == "unknown" and "src" in dirs:
                    if any((path / "src").glob("*.py")):
                        kind = "python"
                found[path] = dict(
                    name=path.name,
                    path=str(path),
                    root_group=group,
                    has_git=has_git,
                    project_type=kind or "unknown",
                    errors=[],
                )
                inside = True
            if depth < cfg.max_depth:
                for child in sorted(dirs):
                    if path.name == "toolchain" and child == "go":
                        continue
                    walk(path / child, group, depth + 1, inside)
        except OSError:
            if path in cfg.roots.values() and path.exists():
                raise

    for group, root in cfg.roots.items():
        if fs.assert_safe(root) != root:
            raise ValueError("扫描根已指向其他目录")
        if root.is_dir():
            walk(Path(root), group, 0, False)
    for path in sorted(found, key=lambda p: (len(p.parts), str(p))):
        project = found[path]
        parent = next((p for p in path.parents if p in found), None)
        project.update(
            parent_path=str(parent) if parent else None,
            is_nested_git=project["has_git"]
            and any(found[p]["has_git"] for p in path.parents if p in found),
        )
        yield project


def scan_projects(cfg):
    projects = list(discover(cfg))
    boundaries = {p["path"] for p in projects}
    cutoff = datetime.now(UTC) - timedelta(days=cfg.thresholds["idle_days"])

    def scan(project):
        analyze(project, boundaries, cfg.secret_ignore_paths)
        inspect_git(project, cfg.roots.values())
        project.update(
            secret_risk_count=len(project["secret_files"]),
            last_scanned_at=now(),
            lifecycle_status="idle"
            if datetime.fromisoformat(project["last_modified_at"]) < cutoff
            else "active",
        )
        return project

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(scan, projects))
