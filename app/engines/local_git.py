"""Local-only Git operations. Build and inspect the exact proposed tree in a private index."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from itertools import chain
from pathlib import Path

from app.db import encode
from app.engines.cleaner import checked_project
from app.platform import fs
from app.platform.git_runtime import check_path_parts, git_command, git_environment
from app.scanners.secret_guard import sensitive_name, suspected_token

LIMIT = 95 * 1024**2
DEFAULT_NAME = "ProjHub Local"
DEFAULT_MAIL = "projhub@localhost"
BASE_IGNORE = """# ProjHub · local files
.DS_Store
.projhub-trash/
.archived_pointer.json
.env
.env.*
!.env.example
!.env.sample
!.env.template
*.pem
*.key
*.p12
*.pfx
*.keystore
*.jks
id_rsa*
id_dsa*
id_ecdsa*
id_ed25519*
credentials.json
service-account*.json
*.log
build/
dist/
frames/
frames_v2/
*.apk
*.aab
*.dmg
*.mp4
*.mov
*.zip
"""
LANG = {
    "python": ".venv/ venv/ __pycache__/ *.py[cod] .pytest_cache/ .tox/ .ruff_cache/ .mypy_cache/ *.egg-info/",
    "flutter": ".dart_tool/ .flutter-plugins* .pub-cache/ android/local.properties ios/Pods/",
    "android": ".gradle/ .idea/ local.properties .cxx/ *.iml",
    "dotnet": "bin/ obj/ .vs/ *.user *.suo",
    "node": "node_modules/ .next/ .nuxt/ coverage/",
    "rust": "target/",
    "go": "*.test *.out",
    "blender": "*.blend[0-9] *.blend@",
}
# Only local configuration needed by ordinary repositories. Avoid executing external
# filters, helpers, custom transports, fsmonitor programs, signers or config includes.
SAFE_KEY = re.compile(
    r"core\.(?:repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|autocrlf|eol|symlinks|quotepath|safecrlf)|user\.(?:name|email)|remote\.[^.]+\.(?:url|fetch|tagopt)|branch\..+\.(?:remote|merge|rebase|vscode-merge-base)|pull\.rebase|push\.default|init\.defaultbranch"
)
SENSITIVE_LINE = re.compile(
    rb"password|passwd|(?:api|access|private)[_-]?key|secret|credential|token|authorization|bearer|https?://[^/\s]*@",
    re.I,
)


def _run(path, *args, env=None, data=b"", ok=(0,)):
    cmd = git_command("--literal-pathspecs", *args)
    try:
        proc = subprocess.run(
            cmd,
            cwd=path,
            env={**git_environment(), **(env or {})},
            input=data,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("无法安全执行本地 Git 操作") from exc
    if proc.returncode not in ok:
        raise ValueError("Git 操作失败，请检查工作区、索引与仓库权限")
    return proc.stdout


def _boundaries(path):
    check_path_parts(path)
    fs.assert_safe(path, must_exist=True)
    if any(os.path.lexists(d / ".git") for d in path.parents):
        raise ValueError("拒绝链接路径或嵌套仓库")
    device = path.stat().st_dev

    def scan(folder):
        with os.scandir(folder) as items:
            for item in items:
                if item.name.lower() == ".git":
                    if folder != path or item.name != ".git":
                        raise ValueError("含有嵌套仓库，需先整理项目边界")
                    continue
                if item.is_dir(follow_symlinks=False):
                    if fs.is_link(Path(item.path)):
                        raise ValueError("项目包含目录链接或连接点")
                    if os.stat(item.path, follow_symlinks=False).st_dev != device:
                        raise ValueError("项目含有其他挂载卷")
                    if item.name == ".projhub-trash":
                        raise ValueError("项目含临时回收站")
                    scan(Path(item.path))

    scan(path)


def check_repo(path: Path):
    """Fail closed on nonstandard repos. Callers must still use an isolated Git environment."""
    _boundaries(path)
    repo = path / ".git"
    if fs.is_link(repo) or not repo.is_dir() or not (repo / "config").is_file():
        raise ValueError("需要普通本地 .git 目录，不能操作链接工作树")
    forbidden = (
        "commondir",
        "worktrees",
        "modules",
        "config.worktree",
        "shallow",
        "objects/info/alternates",
        "objects/info/http-alternates",
        "info/grafts",
        "refs/replace",
        "rebase-merge",
        "rebase-apply",
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "BISECT_LOG",
        "sequencer",
    )
    if any(os.path.lexists(repo / rel) for rel in forbidden):
        raise ValueError("仓库存在外部引用、子模块或未完成的 Git 操作")
    device = path.stat().st_dev
    for entry in chain((repo,), repo.rglob("*")):
        st = entry.lstat()
        if (
            st.st_dev != device
            or fs.is_link(entry)
            or not fs.owned(entry)
            or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode))
            or (
                stat.S_ISREG(st.st_mode)
                and st.st_nlink != 1
                and "objects" not in entry.relative_to(repo).parts
            )
            or entry.name.endswith(".lock")
        ):
            raise ValueError("仓库元数据含有链接、锁文件或特殊路径")
    raw = _run(path, "config", "--file", str(repo / "config"), "--no-includes", "--list", "-z")
    for item in raw.split(b"\0"):
        if not item:
            continue
        key, _, value = item.partition(b"\n")
        name = key.decode("utf8", "replace").lower()
        if not SAFE_KEY.fullmatch(name) or (name == "core.bare" and value != b"false"):
            raise ValueError("仓库包含未经支持的本地配置，请先人工核实")
    if Path(_run(path, "rev-parse", "--show-toplevel").decode().strip()) != path:
        raise ValueError("无法确认仓库根目录")
    if not _run(path, "symbolic-ref", "-q", "HEAD", ok=(0, 1)).startswith(b"refs/heads/"):
        raise ValueError("请先切换到本地分支")


def _template(kind):
    keys = sorted(LANG) if kind == "mixed" else [kind]
    return BASE_IGNORE + "".join(rule + "\n" for key in keys for rule in LANG.get(key, "").split())


def _identity(path, existing, name, mail):
    if not name and not mail and existing:
        name, mail = (
            _run(path, "config", "--local", "--get", "user." + key, ok=(0, 1)).decode().strip()
            for key in ("name", "email")
        )
    if not name and not mail:
        name, mail = DEFAULT_NAME, DEFAULT_MAIL
    if (
        not re.fullmatch(r"[^<>\x00-\x1f]{1,100}", name)
        or not name.strip()
        or not re.fullmatch(r"[^<>\s\x00-\x1f@]+@[^<>\s\x00-\x1f@]+", mail)
    ):
        raise ValueError("请输入有效的提交人姓名和邮箱")
    return name.strip(), mail


def _guard_file(path, rel, ignore_paths=()):
    target = path / rel
    check_path_parts(Path(rel))
    if (
        fs.is_link(target)
        or target.resolve(strict=True) != target
        or sensitive_name(rel, ignore_paths, root=path)
    ):
        raise ValueError(f"请先排除敏感路径或符号链接 {rel}")
    st = target.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size >= LIMIT:
        raise ValueError(f"不支持特殊文件或达到 95 MiB 的文件 {rel}")
    with fs.open_file(target, "rb") as fp:
        tail = b""
        while chunk := fp.read(256 * 1024):
            buf = tail + chunk
            if suspected_token(buf):
                raise ValueError(f"检测到疑似明文密钥，请先处理 {rel}")
            tail = buf[-256:]
    return st.st_size


def _ignore(path, p, kind):
    target = path / ".gitignore"
    template = _template(p.get("project_type"))
    existing = ""
    if os.path.lexists(target):
        if (
            fs.is_link(target)
            or target.lstat().st_nlink != 1
            or _guard_file(path, ".gitignore") > 256 * 1024
        ):
            raise ValueError("拒绝修改链接或过大的 .gitignore")
        with fs.open_file(target, "rb") as fp:
            existing = fp.read().decode("utf8")
    if kind == "git/ignore":
        if template in existing:
            raise ValueError(".gitignore 已包含当前模板")
        append = ("\n" if existing and not existing.endswith("\n") else "") + template
    elif kind == "git/init" and not target.exists():
        append = template
    else:
        append = ""
    return existing, append


def _review(raw):
    output = []
    private_material = False
    for line in raw.splitlines():
        if line.startswith(b"diff --git "):
            private_material = False
        if b"PRIVATE KEY-----" in line and b"BEGIN" in line:
            private_material = True
        if private_material:
            if b"PRIVATE KEY-----" in line and b"END" in line:
                private_material = False
            line = line[:1] + "[敏感行已隐藏]".encode()
        if SENSITIVE_LINE.search(line) or suspected_token(line):
            line = line[:1] + "[敏感行已隐藏]".encode()
        output.append(line.decode("utf8", "replace"))
    return "\n".join(output)[:24000]


def _init(path):
    _run(path, "init", "-q", "--template=", "--initial-branch=main")


def _stage(path, env):
    _run(path, "read-tree", "HEAD" if _head(path, env) else "--empty", env=env)
    _run(path, "add", "--all", "--", ".", env=env)


def _head(path, env=None):
    return _run(path, "rev-parse", "-q", "--verify", "HEAD", env=env, ok=(0, 1)).decode().strip()


def _proposed(path, tmp, existing, append, ignore_paths=()):
    env = {"GIT_INDEX_FILE": str(tmp / "new-index"), "GIT_WORK_TREE": str(path)}
    if existing:
        env["GIT_DIR"] = str(path / ".git")
        env["GIT_OBJECT_DIRECTORY"] = str(tmp / "objects")
        (tmp / "objects").mkdir()
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = (path / ".git/objects").as_posix()
    else:
        _init(tmp)
        env["GIT_DIR"] = str(tmp / ".git")
    if append:
        (tmp / "exclude").write_bytes(append.encode())
        env.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="core.excludesFile",
            GIT_CONFIG_VALUE_0=(tmp / "exclude").as_posix(),
        )
    if existing and _head(path, env):
        _run(path, "read-tree", "HEAD", env=env)
    raw = _run(path, "ls-files", "--others", "--cached", "--exclude-standard", "-z", env=env)
    sizes = {}
    for name in raw.split(b"\0"):
        if not name:
            continue
        rel = name.decode()
        if rel.endswith("/") or ".." in Path(rel).parts or Path(rel).anchor or ":" in rel:
            raise ValueError("不支持子模块或越界路径")
        if os.path.lexists(path / rel):
            sizes[rel] = _guard_file(path, rel, ignore_paths)
    _stage(path, env)
    if append:
        oid = _run(path, "hash-object", "-w", "--stdin", env=env, data=append.encode()).strip().decode()
        _run(path, "update-index", "--add", "--cacheinfo", "100644", oid, ".gitignore", env=env)
        sizes[".gitignore"] = len(append.encode())
    raw = _run(path, "ls-files", "--stage", "-z", env=env)
    for entry in raw.split(b"\0"):
        if entry:
            meta, _, name = entry.partition(b"\t")
            if not meta.startswith((b"100644 ", b"100755 ")) or name.decode() not in sizes:
                raise ValueError("索引存在子模块、链接或未核实文件")
    args = ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color"]
    files = [
        name.decode() for name in _run(path, *args, "--name-only", "-z", env=env).split(b"\0") if name
    ]
    if not files:
        raise ValueError("没有可提交的文件变更")
    tree = _run(path, "write-tree", env=env).decode().strip()
    raw = _run(path, *args, "--stat", env=env)
    old_sizes = {}
    if existing and _head(path, env):
        for row in _run(path, "ls-tree", "-rlz", "HEAD", env=env).split(b"\0"):
            if row:
                meta, _, file = row.partition(b"\t")
                length = meta.split()[-1]
                if length.isdigit():
                    old_sizes[file.decode()] = int(length)
    selected = [
        f
        for f in files
        if not sensitive_name(f) and max(old_sizes.get(f, 0), sizes.get(f, 0)) <= 128 * 1024
    ][:25]
    if selected:
        raw += _run(path, *args, "--unified=2", "--", *selected, env=env)
    return files, sum(sizes.get(f, 0) for f in files), tree, _review(raw)


def plan_git(cfg, p, *, kind, message="", author_name="", author_email=""):
    path = checked_project(cfg, p)
    existing = os.path.lexists(path / ".git")
    if (
        kind not in ("git/init", "git/ignore", "git/commit")
        or existing != bool(p["has_git"])
        or (kind == "git/init" and existing)
        or (kind == "git/commit" and not existing)
    ):
        raise ValueError("仓库状态与操作不符，请先扫描")
    if existing:
        check_repo(path)
        if _run(path, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--name-only", "-z"):
            raise ValueError("暂存区已有更改，请先自行提交或取消暂存")
    else:
        _boundaries(path)
    before, append = _ignore(path, p, kind)
    name, mail = _identity(path, existing, author_name, author_email)
    head = _head(path) if existing else ""
    branch = _run(path, "symbolic-ref", "HEAD").decode().strip() if existing else "refs/heads/main"
    if kind == "git/ignore":
        files = [".gitignore"]
        size = len(append.encode())
        tree = ""
        diff = "\n".join("+" + s for s in append.splitlines())
        command = "追加 .gitignore 模板，保留原有内容，不提交"
    else:
        message = message.strip() or ("Initial commit" if not existing else "")
        if not message or "\0" in message or suspected_token(message.encode()):
            raise ValueError("需要填写不含密钥的提交说明")
        with tempfile.TemporaryDirectory(prefix="projhub-review-") as tmp:
            files, size, tree, diff = _proposed(
                path, Path(tmp), existing, append, cfg.secret_ignore_paths
            )
        command = ("git init -b main · " if not existing else "") + "git add -A · 本地提交 " + message
    fingerprint = hashlib.sha256(
        encode(
            [
                str(path),
                path.stat().st_ino,
                kind,
                head,
                branch,
                tree,
                before,
                append,
                name,
                mail,
                message,
            ]
        ).encode()
    ).hexdigest()
    return dict(
        files=files,
        bytes=size,
        command=command,
        fingerprint=fingerprint,
        gitignore=append,
        diff=diff,
        author=f"{name} <{mail}>",
        tree=tree,
        head=head,
        branch=branch,
    )


@contextmanager
def _index_lock(repo):
    lock = repo / "index.lock"
    with fs.open_file(lock, "xb") as handle:
        identity = os.fstat(handle.fileno())
        try:
            yield handle
            # Windows cannot rename an open file. Recheck the exact file before replacing.
            handle.close()
            if not os.path.samestat(identity, lock.lstat()):
                raise ValueError("Git 索引锁已被替换")
            os.replace(lock, repo / "index")
        finally:
            handle.close()
            if os.path.lexists(lock) and os.path.samestat(identity, lock.lstat()):
                lock.unlink()


def execute_git(cfg, p, plan, log, *, kind, message="", author_name="", author_email=""):
    current = plan_git(
        cfg, p, kind=kind, message=message, author_name=author_name, author_email=author_email
    )
    if any(plan.get(k) != v for k, v in current.items()):
        raise ValueError("仓库或文件已变化，请重新预览")
    path = checked_project(cfg, p)
    name, mail = _identity(path, p["has_git"], author_name, author_email)
    if current["gitignore"]:
        target = path / ".gitignore"
        mode = "ab" if target.exists() else "xb"
        with fs.open_file(target, mode, 0o644) as fp:
            if os.fstat(fp.fileno()).st_nlink != 1:
                raise ValueError("拒绝写入链接文件")
            fp.write(current["gitignore"].encode())
        log("已写入 .gitignore 模板")
    if kind == "git/ignore":
        return dict(files=[".gitignore"])
    if kind == "git/init":
        _init(path)
    check_repo(path)
    log("使用独立索引核实已确认的提交内容")
    repo = path / ".git"
    with tempfile.TemporaryDirectory(prefix="projhub-index-") as tmp, _index_lock(repo) as lock:
        if _run(path, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--name-only", "-z"):
            raise ValueError("暂存区已有更改，未提交")
        index = Path(tmp) / "index"
        env = {
            "GIT_INDEX_FILE": str(index),
            "GIT_AUTHOR_NAME": name,
            "GIT_COMMITTER_NAME": name,
            "GIT_AUTHOR_EMAIL": mail,
            "GIT_COMMITTER_EMAIL": mail,
        }
        _stage(path, env)
        tree = _run(path, "write-tree", env=env).decode().strip()
        if (
            tree != current["tree"]
            or _head(path) != current["head"]
            or _run(path, "symbolic-ref", "HEAD").decode().strip() != current["branch"]
        ):
            raise ValueError("提交内容与预览不一致，未提交")
        parent = ["-p", current["head"]] if current["head"] else []
        commit = (
            _run(path, "commit-tree", tree, *parent, "-m", message.strip() or "Initial commit", env=env)
            .decode()
            .strip()
        )
        with index.open("rb") as fp:
            shutil.copyfileobj(fp, lock)
        lock.flush()
        os.fsync(lock.fileno())
        _run(
            path,
            "update-ref",
            "-m",
            "ProjHub local commit",
            current["branch"],
            commit,
            current["head"] or "0" * 40,
        )
    log("本地提交完成 " + commit[:12])
    return dict(commit=commit, branch=current["branch"].removeprefix("refs/heads/"))
