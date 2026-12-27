"""GitHub REST reads, explicit private publishing and a pinned-commit Git transport."""

import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

import httpx

from app.db import connect, encode, now
from app.engines.cleaner import checked_project
from app.platform import fs
from app.platform.credentials import read_token
from app.platform.git_runtime import git_command, git_environment, write_askpass
from app.scanners.git_inspector import _git
from app.scanners.secret_guard import sensitive_name, suspected_token

LIMIT = 95 * 1024**2
OWNER = r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}"
NAME = r"[a-zA-Z0-9_.-]{1,100}"
SHA = r"[0-9a-f]{40}"


def client(token):
    if not re.fullmatch("[a-zA-Z0-9_.-]+", token):
        raise ValueError("GitHub 凭据格式无效")
    return httpx.Client(
        base_url="https://api.github.com",
        timeout=15,
        trust_env=False,
        follow_redirects=False,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "User-Agent": "ProjHub-local",
        },
    )


def request(api, route, *, payload=None, allow_missing=False):
    try:
        response = api.get(route) if payload is None else api.post(route, json=payload)
    except httpx.HTTPError as e:
        raise ValueError("GitHub 连接失败，请检查网络") from e
    if allow_missing and response.status_code in (404, 409):
        return None
    if response.status_code not in (200, 201):
        raise ValueError(f"GitHub 返回 HTTP {response.status_code}，请检查仓库名、授权和配额")
    try:
        return response.json()
    except ValueError as e:
        raise ValueError("GitHub 返回内容异常") from e


def account(api):
    data = request(api, "/user")
    login = data.get("login", "")
    if not re.fullmatch(OWNER, login):
        raise ValueError("GitHub 登录名无效")
    return login


def connection():
    with client(read_token()) as api:
        try:
            res = api.get("/user")
        except httpx.HTTPError as e:
            raise ValueError("GitHub 连接失败，请检查网络") from e
        if res.status_code != 200:
            raise ValueError(f"GitHub 身份验证失败，HTTP {res.status_code}")
        login = res.json()["login"]
        return dict(connected=True, login=login, remaining=res.headers.get("x-ratelimit-remaining"))


def validate_repo(repo):
    if not re.fullmatch(f"{OWNER}/{NAME}", repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("请使用有效的 GitHub 仓库名")
    return repo


def private(data, repo):
    if not data or data.get("private") is not True or data.get("full_name", "").lower() != repo.lower():
        raise ValueError("远端不是已确认的 GitHub 私有库，操作已中止")


def create_private(api, repo):
    validate_repo(repo)
    response = request(
        api, "/user/repos", payload={"name": repo.split("/")[1], "private": True, "auto_init": False}
    )
    private(response, repo)


def validate_origin(path):
    urls = _git(path, "config", "--get-all", "remote.origin.url", ok=(0, 1)).decode().splitlines()
    if not urls:
        return None
    m = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+)", urls[0]
    )
    if len(urls) != 1 or not m or _git(path, "config", "--get-all", "remote.origin.pushurl", ok=(0, 1)):
        raise ValueError("仅支持单一、无凭据的 GitHub origin，且不允许额外 pushurl")
    return validate_repo(m[1].removesuffix(".git"))


def head_info(path):
    try:
        branch = _git(path, "symbolic-ref", "--short", "HEAD").decode().strip()
        head = _git(path, "rev-parse", "--verify", "HEAD").decode().strip()
    except RuntimeError as e:
        raise ValueError("请先切换到本地分支并完成初始提交") from e
    if not re.fullmatch(SHA, head) or not branch or branch.startswith("-"):
        raise ValueError("分支或提交无效")
    return branch, head


def _command(path, *args):
    return git_command(
        "-c",
        "credential.helper=",
        "-c",
        "http.followRedirects=false",
        "-c",
        "http.sslVerify=true",
        "-c",
        "push.followTags=false",
        "-c",
        "push.recurseSubmodules=no",
        "-C",
        str(path),
        *args,
    )


def _env(path):
    return git_environment(path, https=True)


def inspect_objects(path, head):
    ids = _git(path, "rev-list", "--objects", "--no-object-names", head)
    info = _git(path, "cat-file", "--batch-check=%(objecttype) %(objectsize) %(objectname)", data=ids)
    blobs = []
    total = 0
    for line in info.splitlines():
        parts = line.split()
        if len(parts) != 3:
            raise ValueError("提交历史不完整，无法检查全部内容")
        kind, size, oid = parts
        if kind in (b"blob", b"commit"):
            if int(size) > LIMIT:
                raise ValueError("提交历史含大于 95 MiB 的文件，请先检查历史对象")
            blobs.append(oid + b"\n")
            total += int(size)
    # Stream object content locally, including deleted files and commit messages.
    with tempfile.TemporaryFile() as ids_file:
        ids_file.writelines(blobs)
        ids_file.seek(0)
        with subprocess.Popen(
            _command(path, "cat-file", "--batch"),
            env=_env(path),
            stdin=ids_file,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                for _ in blobs:
                    line = proc.stdout.readline().split()
                    if len(line) != 3:
                        raise ValueError("无法读取历史对象")
                    remaining = int(line[2])
                    tail = b""
                    while remaining:
                        chunk = proc.stdout.read(min(262144, remaining))
                        if not chunk:
                            raise ValueError("历史文件内容不完整")
                        if suspected_token(tail + chunk):
                            raise ValueError("提交历史中含疑似凭据，禁止推送")
                        tail = chunk[-256:]
                        remaining -= len(chunk)
                    if proc.stdout.read(1) != b"\n":
                        raise ValueError("历史内容格式错误")
                if proc.wait(timeout=5):
                    raise ValueError("历史文件读取失败")
            finally:
                if proc.poll() is None:
                    proc.kill()
    return total


def pre_push(path, head, ignore_paths=()):
    if not (path / ".gitignore").is_file() or fs.is_link(path / ".gitignore"):
        raise ValueError("请先生成 .gitignore 并提交")
    if (path / ".git/shallow").exists():
        raise ValueError("浅克隆无法核查完整历史，请先补全仓库")

    def split(raw):
        return {entry.decode("utf-8", "replace") for entry in raw.split(b"\0") if entry}

    committed = split(_git(path, "ls-tree", "--name-only", "-rz", head))
    if ".gitignore" not in committed:
        raise ValueError("请先提交 .gitignore")
    history = split(
        _git(
            path,
            "log",
            "--no-show-signature",
            "--format=",
            "--name-only",
            "--full-history",
            "--no-renames",
            "--root",
            "-m",
            "-z",
            head,
        )
    )
    for entry in history | committed:
        if sensitive_name(entry, ignore_paths, root=path):
            raise ValueError("历史提交含敏感文件名，请先核对完整历史")
    for entry in split(_git(path, "ls-files", "-z", "--cached", "--others", "--exclude-standard")):
        if sensitive_name(entry, ignore_paths, root=path):
            raise ValueError("含未忽略的敏感文件，请先检查 .gitignore")
        f = path / entry
        if Path(entry).anchor or ".." in Path(entry).parts or ":" in entry:
            raise ValueError("文件路径包含非法路径段")
        if not fs.is_link(f) and f.is_file() and f.stat().st_size > LIMIT:
            raise ValueError("项目存在超过 95 MiB 的文件，请先排除")
    return sorted(committed | history), inspect_objects(path, head)


def plan_github(cfg, p, *, kind, repo_name=""):
    from app.engines.local_git import check_repo

    path = checked_project(cfg, p)
    check_repo(path)
    branch, head = head_info(path)
    origin = validate_origin(path)
    if kind == "github/push":
        if not origin:
            raise ValueError("请先关联 GitHub 私有库")
        repo = origin
    elif origin:
        raise ValueError("origin 已存在，不会覆盖既有映射")
    elif kind == "github/link":
        repo = validate_repo(repo_name)
    elif kind == "github/publish":
        validate_repo("owner/" + repo_name)
    else:
        raise ValueError("无效的 GitHub 操作")
    if kind == "github/link":
        files, size = [".git/config"], 0
    else:
        files, size = pre_push(path, head, cfg.secret_ignore_paths)
    with client(read_token()) as api:
        login = account(api)
        if kind == "github/publish":
            repo = validate_repo(login + "/" + repo_name)
        else:
            private(request(api, "/repos/" + repo), repo)
    command = {
        "github/link": "验证私有状态并添加 origin，不推送文件",
        "github/publish": "创建私有仓库，添加 origin 并推送当前分支的已提交历史",
        "github/push": "推送当前分支的已提交历史，不强制覆盖远端",
    }[kind]
    return dict(
        branch=branch,
        head=head,
        repo=repo,
        login=login,
        command=command,
        files=files,
        bytes=size,
        dest=f"https://github.com/{repo}",
        fingerprint=head,
    )


def push(path, repo, branch, head, token):
    """Use a clean temporary Git config so local helpers cannot see the credential."""
    validate_repo(repo)
    with tempfile.TemporaryDirectory(prefix="projhub-push-") as work:
        temp = Path(work)
        env = _env(temp)
        subprocess.run(
            _command(temp, "init", "--quiet", "--template=", "-b", "main"),
            env=env,
            check=True,
            timeout=10,
            capture_output=True,
        )
        ask = write_askpass(temp)
        env.update(
            GIT_ASKPASS=ask.as_posix(),
            PROJHUB_ASKPASS_TOKEN=token,
            GIT_ALTERNATE_OBJECT_DIRECTORIES=(path / ".git/objects").as_posix(),
            HOME=str(temp),
        )
        result = subprocess.run(
            _command(
                temp,
                "push",
                "--no-verify",
                "--porcelain",
                f"https://github.com/{repo}.git",
                f"{head}:refs/heads/{branch}",
            ),
            env=env,
            capture_output=True,
            timeout=900,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode:
            raise ValueError(
                "推送未完成，请检查仓库权限与分支分叉情况。未执行强推，已创建的私有库会保留。"
            )


def execute_github(cfg, p, plan, log, *, kind, repo_name=""):
    from app.engines.local_git import check_repo

    path = checked_project(cfg, p)
    check_repo(path)
    repo = plan["repo"]
    branch, head = head_info(path)
    if (branch, head) != (plan["branch"], plan["head"]) or validate_origin(path) != (
        repo if kind == "github/push" else None
    ):
        raise ValueError("仓库状态已变化")
    token = read_token()
    with client(token) as api:
        if account(api) != plan["login"]:
            raise ValueError("登录账号已变化，请重新预览")
        if kind == "github/publish":
            log("申请 GitHub 私有仓库")
            create_private(api, repo)
            log(f"私有库已创建 {repo}")
        private(request(api, "/repos/" + repo), repo)
        if kind != "github/push":
            _git(path, "remote", "add", "origin", f"https://github.com/{repo}.git")
            log("已添加无凭据的 origin")
        if kind != "github/link":
            log(f"正在推送 {branch} · {head[:10]}")
            push(path, repo, branch, head, token)
            log("推送成功，设置上游分支")
            check_repo(path)
            if validate_origin(path) != repo:
                raise ValueError("推送已成功，本地 origin 已变化，请手动检查上游")
            _git(path, "update-ref", f"refs/remotes/origin/{branch}", head)
            _git(path, "branch", "--set-upstream-to", f"origin/{branch}", branch)
    return dict(repo=repo, branch=branch, head=head, private=True)


def compare(api, path, repo, branch, head):
    result = dict(ahead=None, behind=None, status="unknown", commits=[])
    ref = request(api, f"/repos/{repo}/branches/{quote(branch, safe='')}", allow_missing=True)
    if not ref:
        result.update(status="missing_branch")
        return result
    sha = ref["commit"]["sha"]
    if not re.fullmatch(SHA, sha):
        return result
    if head == sha:
        return {**result, "ahead": 0, "behind": 0, "status": "identical"}
    local = _git(path, "rev-list", "--max-count=2000", head).decode().splitlines()
    base = None
    if _git(path, "cat-file", "-t", sha, ok=(0, 1, 128)).strip() == b"commit":
        base = sha
        ahead, behind = map(
            int, _git(path, "rev-list", "--left-right", "--count", f"{head}...{sha}").split()
        )
    else:
        # Only send hashes already returned by the remote API. No fetch and no local ref update.
        history = request(api, f"/repos/{repo}/commits?sha={sha}&per_page=100")
        shared = set(local)
        base = next((commit["sha"] for commit in history if commit["sha"] in shared), None)
        if not base:
            return result
        delta = request(api, f"/repos/{repo}/compare/{base}...{sha}?per_page=1")
        ahead = int(_git(path, "rev-list", "--count", f"{base}..{head}"))
        behind = delta["ahead_by"]
    status = "diverged" if ahead and behind else "ahead" if ahead else "behind"
    commits = []
    if ahead:
        subjects = _git(
            path, "log", "--no-show-signature", "--format=%h %s", "-n", "50", f"{base}..{head}"
        ).splitlines()
        for subject in subjects:
            if suspected_token(subject) or re.search(
                rb"(?i)token|secret|password|credential|api.key", subject
            ):
                commits.append(subject.split()[0].decode() + " [已隐藏提交说明]")
            else:
                commits.append(subject[:250].decode("utf-8", "replace"))
    return dict(ahead=ahead, behind=behind, status=status, commits=commits)


def check_all(state, log):
    cfg = state.cfg
    with connect(cfg.db) as c:
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM projects WHERE present=1 AND github_repo_full_name IS NOT NULL"
            )
        ]
    state.github = connection()
    with client(read_token()) as api:
        for p in rows:
            repo = p["github_repo_full_name"]
            branch = p["git_branch"]
            row = dict(
                project_id=p["id"],
                repo=repo,
                branch=branch,
                checked_at=now(),
                status="unknown",
                ahead=None,
                behind=None,
                commits=[],
                visibility="none",
            )
            try:
                path = checked_project(cfg, p)
                validate_repo(repo)
                if validate_origin(path) != repo:
                    raise ValueError("远端配置已变化")
                branch, head = head_info(path)
                row.update(branch=branch, head=head)
                metadata = request(api, "/repos/" + repo, allow_missing=True)
                if not metadata:
                    row["status"] = "unavailable"
                else:
                    row["visibility"] = "private" if metadata.get("private") else "public"
                    row.update(compare(api, path, repo, branch, head))
            except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError):
                row["status"] = "unknown"
            with connect(cfg.db) as c:
                c.execute("INSERT OR REPLACE INTO github_checks VALUES(?,?)", (p["id"], encode(row)))
                c.execute(
                    "UPDATE projects SET github_visibility=? WHERE id=?", (row["visibility"], p["id"])
                )
            log(f"{repo} · {row['status']}")
    return {"checked": len(rows)}
