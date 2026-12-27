"""Per-user login services. Commands never include credentials or invoke a shell."""

import http.client
import json
import os
import plistlib
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import psutil

from app.config import Settings
from app.platform import fs

LABEL = "com.projhub.service"
TASK_SCHEMA = "http://schemas.microsoft.com/windows/2004/02/mit/task"
PLATFORM = sys.platform


def _args(root):
    return ["-m", "app", "--home", str(root), "serve"]


def _healthy(port):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        client.request("GET", "/api/health")
        response = client.getresponse()
        data = json.loads(response.read(4096))
        return response.status == 200 and data.get("status") == "ok" and data.get("database") == "wal"
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        client.close()


def _check_port(port, owned):
    with socket.socket() as sock:
        if PLATFORM != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as error:
            if not owned():
                raise ValueError(f"端口 {port} 已占用，请检查进程或调整 PROJHUB_PORT") from error


def _wait(port, owned):
    for _ in range(60):
        if _healthy(port) and owned():
            return
        time.sleep(0.25)
    raise RuntimeError(f"ProjHub 启动检查失败，请查看日志并核对端口 {port}")


def _status(installed, running, cfg):
    if not installed:
        print("未安装 ProjHub 登录服务。")
    elif not running or not _healthy(cfg.port):
        print("ProjHub 已安装，未运行或健康检查未通过。")
    else:
        print(f"ProjHub 运行正常 http://127.0.0.1:{cfg.port}/")
        return 0
    return 1


def _plist(cfg, home):
    root = cfg.db.parent.parent
    logs = home / "Library/Logs/projhub"
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "PYTHONUNBUFFERED": "1",
        "PYTHONNOUSERSITE": "1",
        "HOME": str(home),
    }
    # Preserve explicit shell overrides, but reread .env at every restart.
    if os.environ.get("PROJHUB_PORT"):
        env["PROJHUB_PORT"] = str(cfg.port)
    if os.environ.get("PROJHUB_INTERVAL_HOURS"):
        env["PROJHUB_INTERVAL_HOURS"] = str(cfg.interval_hours)
    return plistlib.dumps(
        {
            "Label": LABEL,
            "WorkingDirectory": str(root),
            "ProgramArguments": [sys.executable, *_args(root)],
            "EnvironmentVariables": env,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 20,
            "ExitTimeOut": 60,
            "Umask": 0o077,
            "ProcessType": "Background",
            "StandardOutPath": str(logs / "stdout.log"),
            "StandardErrorPath": str(logs / "stderr.log"),
        }
    )


def _domain(home):
    import pwd

    uid = os.getuid()
    if uid == 0 or Path(pwd.getpwuid(uid).pw_dir).resolve() != home:
        raise ValueError("请使用当前登录用户的主目录环境，不要使用 sudo")
    return f"gui/{uid}"


def _launch(*args, check=True):
    return subprocess.run(
        ["/bin/launchctl", *args], capture_output=True, text=True, timeout=30, check=check
    )


def _state(domain, path):
    result = _launch("print", f"{domain}/{path.stem}", check=False)
    if result.returncode:
        return None
    if f"path = {path}" not in (line.strip() for line in result.stdout.splitlines()):
        raise ValueError("同名服务由其他位置加载，已停止操作")
    return result.stdout


def _mac_owns(state, port):
    match = re.search(r"(?m)^\s*pid = (\d+)\s*$", state or "")
    if not match:
        return False
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-t", "-a", "-p", match[1], f"-iTCP@127.0.0.1:{port}", "-sTCP:LISTEN"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return match[1] in result.stdout.splitlines()


def _check_file(path):
    fs.assert_safe(path)
    if path.exists():
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or not fs.owned(path)
            or info.st_nlink != 1
            or (not fs.WIN and info.st_mode & 0o022)
        ):
            raise ValueError(f"文件类型、所有者或权限异常 {path}")


def _previous(path, root):
    _check_file(path)
    if not path.exists():
        return None
    with fs.open_file(path, "rb") as stream:
        raw = stream.read()
    data = plistlib.loads(raw)
    args = (
        [sys.executable, *_args(root)]
        if path.stem == LABEL
        else [str(root / ".venv/bin/python"), "-m", "app"]
    )
    if (
        isinstance(data, dict)
        and data.get("Label") == path.stem
        and data.get("WorkingDirectory") == str(root)
        and data.get("ProgramArguments") == args
        and "Program" not in data
    ):
        return raw
    return None


def _existing(plist, root):
    previous = _previous(plist, root)
    if previous is None and plist.exists():
        raise ValueError(f"同名配置属于其他服务或安装目录，已保留 {plist}")
    legacy = []
    for candidate in plist.parent.glob("*.projhub.plist"):
        if not re.fullmatch(r"[\w.-]+\.projhub", candidate.stem):
            continue
        try:
            if _previous(candidate, root):
                legacy.append(candidate)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
    if len(legacy) + int(previous is not None) > 1:
        raise ValueError("发现多个匹配的登录服务，已停止操作，请手动核对")
    return previous, next(iter(legacy), None)


def _save(path, contents):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".projhub-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(contents)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        _check_file(path)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _mac(action, cfg):
    home = Path.home().resolve()
    domain = _domain(home)
    plist = home / "Library/LaunchAgents" / (LABEL + ".plist")
    logs = home / "Library/Logs/projhub"
    previous, legacy = _existing(plist, cfg.db.parent.parent)
    state = _state(domain, plist)
    if state and previous is None:
        raise ValueError("同名服务已加载但缺少可核对的配置")
    old = legacy or plist
    if legacy:
        state = _state(domain, legacy)
        print("检测到当前目录的旧版 ProjHub 登录服务。")
    if action == "status":
        return _status(old.exists(), _mac_owns(state, cfg.port), cfg)
    if action == "uninstall":
        if state:
            _launch("bootout", f"{domain}/{old.stem}")
        old.unlink(missing_ok=True)
        return 0

    data = _plist(cfg, home)
    for filename in ("stdout.log", "stderr.log"):
        _check_file(logs / filename)
    _check_port(cfg.port, lambda: _mac_owns(state, cfg.port))
    fs.mkdir(plist.parent, parents=True, exist_ok=True)
    fs.mkdir(logs, parents=True, exist_ok=True)
    if state:
        _launch("bootout", f"{domain}/{old.stem}")
    try:
        _save(plist, data)
        _launch("bootstrap", domain, str(plist))
        _wait(cfg.port, lambda: _mac_owns(_state(domain, plist), cfg.port))
        if legacy:
            # Leave the old plist intact until the replacement really owns the socket.
            legacy.unlink()
    except BaseException:
        if _state(domain, plist):
            _launch("bootout", f"{domain}/{LABEL}")
        if previous is None:
            plist.unlink(missing_ok=True)
        else:
            _save(plist, previous)
        if state:
            _launch("bootstrap", domain, str(old))
        raise
    if legacy:
        print(f"已平滑替换旧版登录服务为 {LABEL}。")
    return 0


def _system_tool(name):
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _sid():
    # A SID is independent of Windows display language, domain aliases and console encoding.
    result = subprocess.run(
        [_system_tool("whoami.exe"), "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        timeout=10,
        check=True,
    )
    match = re.search(rb"S-1-\d+(?:-\d+)+", result.stdout)
    if not match:
        raise ValueError("无法确认当前用户身份")
    return match[0].decode("ascii")


def _task(root, pythonw, sid, args):
    task = ET.Element("Task", version="1.2", xmlns=TASK_SCHEMA)
    trigger = ET.SubElement(ET.SubElement(task, "Triggers"), "LogonTrigger")
    ET.SubElement(trigger, "UserId").text = sid
    principal = ET.SubElement(ET.SubElement(task, "Principals"), "Principal", id="Author")
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(task, "Settings")
    for key, value in {
        "MultipleInstancesPolicy": "IgnoreNew",
        "DisallowStartIfOnBatteries": "false",
        "StopIfGoingOnBatteries": "false",
        "StartWhenAvailable": "true",
        "ExecutionTimeLimit": "PT0S",
    }.items():
        ET.SubElement(settings, key).text = value
    command = ET.SubElement(ET.SubElement(task, "Actions", Context="Author"), "Exec")
    ET.SubElement(command, "Command").text = str(pythonw)
    ET.SubElement(command, "Arguments").text = subprocess.list2cmdline(args)
    ET.SubElement(command, "WorkingDirectory").text = str(root)
    return ET.tostring(task, encoding="utf-16", xml_declaration=True)


def _schtasks(action, *args, check=True):
    return subprocess.run(
        [_system_tool("schtasks.exe"), action, "/TN", LABEL, *args],
        capture_output=True,
        timeout=30,
        check=check,
        stdin=subprocess.DEVNULL,
    )


def _query_task(root, pythonw, sid):
    result = _schtasks("/Query", "/XML", check=False)
    if result.returncode:
        return None
    raw = result.stdout
    if b"\x00" in raw[:80]:
        xml = raw.decode("utf-16")
    else:
        try:
            xml = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            xml = raw.decode("oem")
    task = ET.fromstring(xml.strip())
    ns = {"": TASK_SCHEMA}
    actions = task.find("Actions", ns)
    args = task.findtext("Actions/Exec/Arguments", "", ns)
    expected = subprocess.list2cmdline(_args(root))
    if (
        actions is None
        or len(actions) != 1
        or task.findtext("Principals/Principal/UserId", "", ns) != sid
        or task.findtext("Actions/Exec/Command", "", ns) != str(pythonw)
        or task.findtext("Actions/Exec/WorkingDirectory", "", ns) != str(root)
        or not re.fullmatch(re.escape(expected) + r"(?: --port \d+)?", args)
    ):
        raise ValueError("同名计划任务不属于当前用户和安装目录，已停止操作")
    return xml.encode("utf-16")


def _register(data, replace):
    with tempfile.TemporaryDirectory(prefix="projhub-") as tmp:
        path = Path(tmp) / "service.xml"
        path.write_bytes(data)
        _schtasks("/Create", "/XML", str(path), *(["/F"] if replace else []))


def _win_owns(port, root):
    for connection in psutil.net_connections(kind="tcp4"):
        if connection.status != psutil.CONN_LISTEN or connection.laddr != ("127.0.0.1", port):
            continue
        try:
            cmd = psutil.Process(connection.pid).cmdline()
        except psutil.Error:
            continue
        if cmd and Path(cmd[0]).name.lower() == "pythonw.exe" and cmd[1:6] == _args(root):
            return True
    return False


def _windows(action, cfg):
    root = cfg.db.parent.parent
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    sid = _sid()
    previous = _query_task(root, pythonw, sid)

    def running():
        return _win_owns(cfg.port, root)

    if action == "status":
        return _status(previous is not None, previous is not None and running(), cfg)
    if action == "uninstall":
        if previous is not None:
            _schtasks("/End")
            _schtasks("/Delete", "/F")
        return 0
    if not pythonw.is_file():
        raise ValueError("当前 Python 环境缺少 pythonw.exe，请使用完整 Windows Python 安装")
    args = _args(root)
    if os.environ.get("PROJHUB_PORT"):
        args.extend(["--port", str(cfg.port)])
    data = _task(root, pythonw, sid, args)
    _check_port(cfg.port, lambda: previous is not None and running())
    was_running = previous is not None and running()
    if previous is not None:
        _schtasks("/End")
    registered = False
    try:
        _register(data, previous is not None)
        registered = True
        _schtasks("/Run")
        _wait(cfg.port, running)
    except BaseException:
        if registered:
            _schtasks("/End", check=False)
            if previous is None:
                _schtasks("/Delete", "/F")
            else:
                _register(previous, True)
        if was_running:
            _schtasks("/Run")
        raise
    return 0


def manage(action: str, cfg: Settings) -> int:
    try:
        if action == "print-plist":
            sys.stdout.buffer.write(_plist(cfg, Path.home().resolve()))
            return 0
        if action not in ("install", "uninstall", "status"):
            raise ValueError("不支持的服务操作")
        if PLATFORM == "darwin":
            result = _mac(action, cfg)
        elif PLATFORM == "win32":
            result = _windows(action, cfg)
        else:
            raise ValueError("登录服务仅支持 macOS 和 Windows")
        if action == "install":
            print(f"ProjHub 已启用并通过健康检查 http://127.0.0.1:{cfg.port}/")
        elif action == "uninstall":
            print("已卸载 ProjHub 登录服务，项目、配置、数据库和日志均保留。")
        return result
    except (
        OSError,
        ValueError,
        RuntimeError,
        plistlib.InvalidFileException,
        ET.ParseError,
        subprocess.SubprocessError,
        psutil.Error,
    ) as error:
        print(f"ProjHub 服务操作失败，{error}", file=sys.stderr)
        return 1
