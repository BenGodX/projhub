"""Read local Git metadata only, without a fetch or index refresh."""

import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from app.platform import fs
from app.platform.git_runtime import GitUnavailable, git_command, git_environment, host_safe_config


def _git(path, *args, data=None, ok=(0,)):
    cmd = git_command(
        "-c",
        "core.untrackedCache=false",
        "-c",
        "core.quotePath=false",
        "-c",
        "core.preloadindex=false",
        *args,
    )
    result = subprocess.run(
        cmd,
        cwd=path,
        input=data or b"",
        capture_output=True,
        timeout=8,
        env=git_environment(path),
    )
    if result.returncode not in ok:
        raise RuntimeError("Git 检查失败")
    return result.stdout


def _remote(raw):
    if not raw:
        return None, None
    scp = re.fullmatch(r"(?:[^/@:]+@)?([\w.-]+):([\w./-]+)", raw)
    if scp and "://" not in raw:
        host, name = scp.groups()
    else:
        url = urlsplit(raw)
        host, name = url.hostname, url.path.strip("/")
    if not host or not re.fullmatch(r"[\w.-]+", host) or not re.fullmatch(r"[\w./-]+", name):
        return "已配置本地或其他远端", None
    name = name.removesuffix(".git")
    if host.lower() == "github.com" and re.fullmatch(r"[\w.-]+/[\w.-]+", name):
        return f"https://github.com/{name}", name
    return f"{host}/{name}", None


def _status(project, raw):
    entries = iter(raw.decode("utf-8", "replace").split("\0"))
    for line in entries:
        if not line:
            continue
        if line.startswith("# branch.head "):
            project["git_branch"] = line.split(" ", 2)[2]
        elif line.startswith("# branch.oid "):
            oid = line.split(" ", 2)[2]
            project["git_head"] = None if oid == "(initial)" else oid
        elif line.startswith("# branch.ab "):
            _, _, ahead, behind = line.split()
            project.update(git_ahead=int(ahead), git_behind=abs(int(behind)))
        elif line.startswith("? "):
            project["git_untracked_count"] += 1
            if len(project["changes"]) < 100:
                project["changes"].append(line)
        elif line[0] in "12u":
            project["git_dirty_count"] += 1
            parts = line.split(" ", {"1": 8, "2": 9, "u": 10}[line[0]])
            if line[0] == "2":
                next(entries, None)
            if len(project["changes"]) < 100:
                project["changes"].append(f"{parts[1]} {parts[-1]}")


def large_history(path):
    objects = _git(path, "rev-list", "--objects", "--all")
    if len(objects) > 12 * 1024 * 1024:
        raise ValueError("历史对象清单过大")
    details = _git(path, "cat-file", "--batch-check=%(objecttype) %(objectsize) %(rest)", data=objects)
    blobs = []
    for item in details.decode("utf-8", "replace").splitlines():
        kind, _, tail = item.partition(" ")
        size, _, name = tail.partition(" ")
        if kind == "blob" and size.isdigit() and int(size) > 50 * 1024**2:
            blobs.append({"rel_path": name, "bytes": int(size)})
    return sorted(blobs, key=lambda b: -b["bytes"])[:20]


def inspect_git(project, roots):
    project.update(
        git_head=None,
        history_large_files=[],
        git_branch=None,
        git_remote_url=None,
        github_repo_full_name=None,
        git_dirty_count=0,
        git_untracked_count=0,
        git_ahead=0,
        git_behind=0,
        last_commit_at=None,
        changes=[],
    )
    if not project["has_git"]:
        return
    path = Path(project["path"])
    marker = path / ".git"
    try:
        if fs.is_link(marker):
            raise RuntimeError()
        if marker.is_file():
            with fs.open_file(marker, "rb") as f:
                ref = f.readline(4096)
            if not ref.startswith(b"gitdir: "):
                raise RuntimeError()
            gitdir = (path / ref[8:].strip().decode("utf-8")).resolve()
            if not any(gitdir.is_relative_to(root) for root in roots):
                raise RuntimeError()
            common = gitdir / "commondir"
            if common.is_file():
                parent = (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
                if not any(parent.is_relative_to(root) for root in roots):
                    raise RuntimeError()
        # Disable any local clean filters, which Git status could otherwise execute.
        keys = _git(path, "config", "--includes", "--name-only", "--list", "-z").decode(
            "utf-8", "replace"
        )
        key_list = [k for k in keys.split("\0") if k]
        local_keys = {k.lower() for k in key_list}
        overrides = []
        for key in key_list:
            if key.startswith("filter.") and key.endswith((".process", ".clean")):
                overrides.extend(["-c", f"{key}="])
        for key, value in host_safe_config().items():
            if key not in local_keys:
                overrides.extend(["-c", f"{key}={value}"])
        raw = _git(
            path,
            *overrides,
            "status",
            "--porcelain=v2",
            "-z",
            "--branch",
            "--ignore-submodules=all",
            "-unormal",
        )
        _status(project, raw)
        remote = (
            _git(path, "config", "--local", "--get", "remote.origin.url", ok=(0, 1))
            .decode("utf-8", "replace")
            .strip()
        )
        project["git_remote_url"], project["github_repo_full_name"] = _remote(remote)
        if project["git_head"]:
            project["last_commit_at"] = (
                _git(path, "log", "--no-show-signature", "-1", "--format=%cI", "HEAD").decode().strip()
            )
        if project.get("git_dir_bytes", 0) > 50 * 1024**2:
            project["history_large_files"] = large_history(path)
        if project["secret_files"]:
            data = b"\0".join(Path(p).as_posix().encode() for p in project["secret_files"]) + b"\0"
            ignored = set(
                _git(path, "check-ignore", "-z", "--stdin", data=data, ok=(0, 1))
                .decode("utf-8", "replace")
                .split("\0")
            )
            project["secret_files"] = [p for p in project["secret_files"] if p not in ignored]
    except GitUnavailable as exc:
        project["errors"].append(str(exc))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        project["errors"].append("Git 元数据无法完整读取，需人工核对")
