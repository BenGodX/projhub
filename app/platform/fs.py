"""Non-following filesystem operations. Never create a missing volume while pinned."""

import ctypes
import os
import stat
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PureWindowsPath

WIN = os.name == "nt"
_pin = ContextVar("pinned_volume", default=None)


def is_junction(path):
    return os.path.isjunction(path)


def is_link(path):
    return os.path.islink(path) or is_junction(path)


def owned(path):
    return WIN or Path(path).lstat().st_uid == os.getuid()


def private(path):
    return owned(path) and (WIN or not Path(path).lstat().st_mode & 0o077)


def windows_segments(path):
    win = PureWindowsPath(path)
    if win.drive.startswith("\\\\") or any(
        ":" in p or p in {".", ".."} or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
        for p in win.parts[1 if win.anchor else 0 :]
    ):
        raise ValueError("路径含网络共享、保留名称或备用数据流")
    return win


def relative(value):
    """Require a normalized POSIX relative path on both platforms."""
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("无效的相对路径")
    parts = value.split("/")
    if any(not name or name in {".", ".."} or ":" in name for name in parts):
        raise ValueError("相对路径越界")
    if WIN:
        windows_segments(value)
    return Path(*parts)


def assert_safe(path, *, must_exist=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("拒绝相对或越界路径")
    if WIN:
        windows_segments(path)
        for p in (*reversed(path.parents), path):
            if is_link(p) or (
                p.exists()
                and getattr(p.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("拒绝链接、重解析点或目录联接")
    if path.resolve(strict=must_exist) != path or is_link(path):
        raise ValueError("路径指向其他位置")
    return path


def windows_protected(path, env=None, home=None):
    env = os.environ if env is None else env
    p = windows_segments(path)
    user = PureWindowsPath(home or env.get("USERPROFILE") or Path.home())
    system = env.get("SystemDrive", "C:")
    deny = [
        env.get(key) or system + "\\" + default
        for key, default in (
            ("SystemRoot", "Windows"),
            ("ProgramFiles", "Program Files"),
            ("ProgramFiles(x86)", "Program Files (x86)"),
            ("ProgramData", "ProgramData"),
        )
    ]
    deny.extend(
        [
            env.get("APPDATA") or user / "AppData/Roaming",
            env.get("LOCALAPPDATA") or user / "AppData/Local",
            user / "AppData",
        ]
    )
    return (
        not p.is_absolute()
        or p.parent == p
        or user.is_relative_to(p)
        or any(p.is_relative_to(d) or PureWindowsPath(d).is_relative_to(p) for d in deny if d)
    )


def validate_root(path):
    path = assert_safe(Path(path).expanduser())
    if WIN:
        protected = windows_protected(path)
    else:
        protected = Path.home().is_relative_to(path) or any(
            path.is_relative_to(d)
            for d in (
                Path("/System"),
                Path("/Library"),
                Path("/Applications"),
                Path("/Volumes"),
                Path.home() / "Library",
            )
        )
    if protected:
        raise ValueError(f"受保护的目录 {path}")
    return path


@contextmanager
def pin_volume(root):
    root = assert_safe(root, must_exist=True)
    info = root.stat()
    token = _pin.set((root, info))
    try:
        yield
    finally:
        _pin.reset(token)


def _check_parent(path, fd):
    pin = _pin.get()
    if pin:
        root, st = pin
        if not path.is_relative_to(root) or not os.path.samestat(root.lstat(), st):
            raise ValueError("归档卷已替换或断开")
        if (os.fstat(fd) if fd is not None else path.stat()).st_dev != st.st_dev:
            raise ValueError("目标已离开归档卷")


@contextmanager
def directory(path, *, writing=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("拒绝相对路径或目录跳转")
    fd = None
    try:
        if WIN:
            assert_safe(path, must_exist=True)
            if not path.is_dir():
                raise NotADirectoryError(str(path))
        else:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            fd = os.open(path.anchor, flags)
            for part in path.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
        if writing:
            _check_parent(path, fd)
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def listdir(path):
    with directory(path) as fd:
        return os.listdir(path if WIN else fd)


def mkdir(path, *, parents=False, exist_ok=False, mode=0o700):
    path = Path(path)
    if parents and not path.parent.is_dir():
        if path.parent == path or (_pin.get() and path == _pin.get()[0]):
            raise ValueError("禁止创建挂载点")
        mkdir(path.parent, parents=True, exist_ok=True, mode=mode)
    if WIN:
        assert_safe(path)
    with directory(path.parent, writing=True) as fd:
        try:
            if WIN:
                path.mkdir(mode=mode)
            else:
                os.mkdir(path.name, mode, dir_fd=fd)
        except FileExistsError:
            if not exist_ok or is_link(path) or not path.is_dir():
                raise
        if is_link(path):
            raise ValueError("目录已替换")


def open_file(path, mode, permissions=0o600):
    path = Path(path)
    flags = {
        "rb": os.O_RDONLY,
        "xb": os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        "ab": os.O_WRONLY | os.O_APPEND | os.O_CREAT,
        "wb": os.O_WRONLY | os.O_CREAT,
    }[mode]
    if WIN:
        assert_safe(path)
    with directory(path.parent, writing=mode != "rb") as fd:
        if WIN:
            out = os.open(path, flags | os.O_BINARY, permissions)
        else:
            out = os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, permissions, dir_fd=fd)
        try:
            info = os.fstat(out)
            if not stat.S_ISREG(info.st_mode) or (mode != "rb" and info.st_nlink != 1):
                raise ValueError("只允许常规文件，禁止写入硬链接")
            if mode == "wb":
                os.ftruncate(out, 0)
            return os.fdopen(out, mode)
        except BaseException:
            os.close(out)
            raise


def link(source, target):
    assert_safe(source, must_exist=True)
    if WIN:
        assert_safe(target)
    with directory(source.parent) as src, directory(target.parent, writing=True) as dst:
        if WIN:
            os.link(source, target)
        else:
            os.link(source.name, target.name, src_dir_fd=src, dst_dir_fd=dst, follow_symlinks=False)


def symlink(text, target):
    if WIN:
        raise ValueError("Windows 不复制链接或目录联接")
    with directory(target.parent, writing=True) as fd:
        os.symlink(text, target.name, dir_fd=fd)


def move(source, target):
    """Exclusive rename on macOS and Windows. Do not replace a concurrent restore."""
    if WIN:
        assert_safe(source, must_exist=True)
        assert_safe(target)
    with directory(source.parent, writing=True) as src, directory(target.parent, writing=True) as dest:
        if os.path.lexists(target):
            raise ValueError("目的地已存在，拒绝覆盖")
        if WIN:
            os.rename(source, target)
        elif sys.platform == "darwin":
            lib = ctypes.CDLL(None, use_errno=True)
            if lib.renameatx_np(src, os.fsencode(source.name), dest, os.fsencode(target.name), 0x4):
                err = ctypes.get_errno()
                raise OSError(err, os.strerror(err))
        else:
            os.rename(source.name, target.name, src_dir_fd=src, dst_dir_fd=dest)


def remove_entry(path, *, empty_dir=False):
    """Remove one leaf only. Purge never recursively follows a path."""
    if WIN:
        assert_safe(path, must_exist=True)
    with directory(path.parent, writing=True) as fd:
        if WIN:
            if empty_dir:
                path.rmdir()
            else:
                path.unlink()
        else:
            (os.rmdir if empty_dir else os.unlink)(path.name, dir_fd=fd)
