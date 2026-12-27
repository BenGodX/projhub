"""Service tests never call the system service managers or open a local port."""

import os
import plistlib
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import load_settings
from app.platform import service

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def installation(tmp_path):
    if os.name == "nt":
        pytest.skip("macOS shell compatibility entry point")
    root = tmp_path.resolve() / "管理 & 开发" / "projhub"
    home = tmp_path.resolve() / "测试 HOME"
    home.mkdir()
    shutil.copytree(ROOT / "app", root / "app", ignore=shutil.ignore_patterns("__pycache__"))
    (root / ".venv").symlink_to(Path(sys.prefix), target_is_directory=True)
    (root / "pyproject.toml").touch()
    shutil.copy2(ROOT / "config.example.yaml", root / "config.yaml")
    shutil.copytree(ROOT / "scripts", root / "scripts")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "GITHUB_TOKEN": "DO_NOT_SERIALIZE"}
    return root, home, env


def preview(root, env):
    return subprocess.run(
        [str(root / "scripts/install_launchagent.sh"), "--print-plist"],
        env=env,
        cwd=root.parent,
        capture_output=True,
        timeout=10,
    )


def test_launchagent_plist(installation):
    root, home, env = installation
    result = preview(root, env)
    assert result.returncode == 0, result.stderr
    if Path("/usr/bin/plutil").exists():
        subprocess.run(["/usr/bin/plutil", "-lint", "-"], input=result.stdout, check=True)
    data = plistlib.loads(result.stdout)
    assert data["Label"] == "com.projhub.service"
    program = data["ProgramArguments"]
    assert Path(program[0]).samefile(root / ".venv/bin/python")
    assert program[1:] == [
        "-m",
        "app",
        "--home",
        str(root),
        "serve",
    ]
    assert data["WorkingDirectory"] == str(root)
    assert data["RunAtLoad"] and data["KeepAlive"]
    assert data["Umask"] == 0o077
    for key in ("StandardOutPath", "StandardErrorPath"):
        assert Path(data[key]).parent == home / "Library/Logs/projhub"
    assert "PROJHUB_PORT" not in data["EnvironmentVariables"]
    assert b"DO_NOT_SERIALIZE" not in result.stdout
    assert not list(home.iterdir())
    assert not (root / "data").exists()


def test_launchagent_preview_overrides(installation):
    root, home, env = installation
    dotenv = root / ".env"
    dotenv.write_text("PROJHUB_PORT=9000\nGITHUB_TOKEN=KEEP_PRIVATE\n")
    dotenv.chmod(0o600)
    result = preview(root, env | {"PROJHUB_PORT": "9060", "PROJHUB_INTERVAL_HOURS": "2"})
    values = plistlib.loads(result.stdout)["EnvironmentVariables"]
    assert values["PROJHUB_PORT"] == "9060"
    assert float(values["PROJHUB_INTERVAL_HOURS"]) == 2
    assert not any("TOKEN" in key for key in values)
    assert b"KEEP_PRIVATE" not in result.stdout
    dotenv.write_text("PROJHUB_PORT=0\n")
    assert preview(root, env).returncode != 0
    assert not list(home.iterdir())


@pytest.mark.parametrize("script", ["install_launchagent.sh", "uninstall_launchagent.sh"])
def test_script_syntax(installation, script):
    root, home, env = installation
    path = root / "scripts" / script
    assert os.access(path, os.X_OK)
    subprocess.run(["/bin/sh", "-n", str(path)], check=True, env=env)
    assert not list(home.iterdir())


@pytest.fixture
def install_dir(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "用户"
    root = home / "项目 & 配置"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GITHUB_TOKEN", "DO_NOT_SERIALIZE")
    monkeypatch.delenv("PROJHUB_PORT", raising=False)
    monkeypatch.setattr(service, "_check_port", lambda *args: None)
    monkeypatch.setattr(service, "_healthy", lambda port: True)
    monkeypatch.setattr(service.time, "sleep", lambda seconds: None)
    return SimpleNamespace(root=root, home=home, cfg=load_settings(root), calls=[])


@pytest.fixture
def mac(install_dir, monkeypatch):
    env = install_dir
    monkeypatch.setattr(service, "PLATFORM", "darwin")
    monkeypatch.setattr(service, "_domain", lambda home: "gui/500")
    directory = env.home / "Library/LaunchAgents"
    directory.mkdir(parents=True)
    env.plist = directory / (service.LABEL + ".plist")
    env.old = directory / "com.example.projhub.plist"
    env.loaded = {}

    def run(args, **kwargs):
        if args[0] == "/usr/sbin/lsof":
            return SimpleNamespace(stdout="400\n")
        assert args[0] == "/bin/launchctl"
        if args[1] == "print":
            path = env.loaded.get(args[2])
            return SimpleNamespace(returncode=0 if path else 1, stdout=f"path = {path}\n pid = 400")
        env.calls.append(args[1:])
        if args[1] == "bootstrap":
            path = Path(args[3])
            assert path.is_file()
            env.loaded[f"{args[2]}/{path.stem}"] = path
        else:
            assert args[1] == "bootout"
            del env.loaded[args[2]]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(service.subprocess, "run", run)
    return env


def legacy(mac, **updates):
    data = {
        "Label": mac.old.stem,
        "WorkingDirectory": str(mac.root),
        "ProgramArguments": [str(mac.root / ".venv/bin/python"), "-m", "app"],
    } | updates
    mac.old.write_bytes(plistlib.dumps(data))
    mac.old.chmod(0o600)
    mac.loaded[f"gui/500/{mac.old.stem}"] = mac.old


def test_mac_upgrade_status_uninstall(mac, capsys):
    legacy(mac)
    assert service.manage("status", mac.cfg) == 0
    assert service.manage("install", mac.cfg) == 0
    assert "替换旧版" in capsys.readouterr().out
    assert mac.plist.is_file() and not mac.old.exists()
    assert mac.calls == [
        ["bootout", f"gui/500/{mac.old.stem}"],
        ["bootstrap", "gui/500", str(mac.plist)],
    ]
    assert service.manage("status", mac.cfg) == 0
    assert service.manage("uninstall", mac.cfg) == 0
    assert not mac.plist.exists() and not mac.loaded
    assert service.manage("status", mac.cfg) == 1


@pytest.mark.parametrize("existing", ["legacy", "current", "absent"])
def test_mac_failed_install_restores_previous(mac, monkeypatch, existing):
    if existing == "legacy":
        legacy(mac)
    elif existing == "current":
        assert service.manage("install", mac.cfg) == 0
    loaded = mac.loaded.copy()
    before = {p: p.read_bytes() for p in loaded.values()}
    monkeypatch.setattr(service, "_healthy", lambda port: False)
    assert service.manage("install", mac.cfg) == 1
    assert loaded == mac.loaded
    assert {p: p.read_bytes() for p in mac.plist.parent.iterdir()} == before


@pytest.mark.parametrize(
    "update",
    [
        {"Label": "other"},
        {"WorkingDirectory": "other"},
        {"ProgramArguments": ["other"]},
        {"Program": "other"},
    ],
)
def test_mac_preserves_other_services(mac, update):
    legacy(mac, **update)
    assert service.manage("uninstall", mac.cfg) == 0
    assert mac.old.is_file() and not mac.calls
    mac.old.rename(mac.plist)
    assert service.manage("install", mac.cfg) == 1
    assert mac.plist.is_file() and not mac.calls


def test_mac_refuses_wrong_loaded_path(mac):
    mac.loaded[f"gui/500/{service.LABEL}"] = mac.old
    assert service.manage("install", mac.cfg) == 1
    assert not mac.calls


@pytest.fixture
def windows(install_dir, monkeypatch):
    env = install_dir
    env.pythonw = env.root / "Scripts/pythonw.exe"
    env.pythonw.parent.mkdir()
    env.pythonw.touch()
    monkeypatch.setattr(service, "PLATFORM", "win32")
    monkeypatch.setattr(sys, "executable", str(env.pythonw.with_name("python.exe")))
    env.xml = None
    env.running = False
    env.sid = "S-1-5-21-9900-1234"

    def run(args, **kwargs):
        if args[0].endswith("whoami.exe"):
            return SimpleNamespace(stdout=f'"user","{env.sid}"'.encode())
        assert args[0].endswith("schtasks.exe")
        assert args[2:4] == ["/TN", "com.projhub.service"]
        env.calls.append(args[1])
        if args[1] == "/Query":
            return SimpleNamespace(returncode=0 if env.xml else 1, stdout=env.xml)
        if args[1] == "/Create":
            assert ("/F" in args) == bool(env.xml)
            env.xml = Path(args[args.index("/XML") + 1]).read_bytes()
        elif args[1] == "/Run":
            env.running = True
        elif args[1] == "/End":
            env.running = False
        else:
            assert args[1] == "/Delete"
            env.xml = None
        return SimpleNamespace(returncode=0)

    def connections(kind):
        assert kind == "tcp4"
        if not env.running:
            return []
        return [SimpleNamespace(status="LISTEN", laddr=("127.0.0.1", env.cfg.port), pid=40)]

    monkeypatch.setattr(service.psutil, "net_connections", connections)
    monkeypatch.setattr(
        service.psutil,
        "Process",
        lambda pid: SimpleNamespace(
            cmdline=lambda: [str(env.pythonw), "-m", "app", "--home", str(env.root), "serve"]
        ),
    )
    monkeypatch.setattr(service.subprocess, "run", run)
    return env


def test_windows_task_install_status_uninstall(windows):
    w = windows
    assert service.manage("status", w.cfg) == 1
    assert service.manage("install", w.cfg) == 0
    assert "DO_NOT_SERIALIZE" not in w.xml.decode("utf-16")
    task = ET.fromstring(w.xml)
    ns = {"": service.TASK_SCHEMA}

    def value(field):
        return task.findtext(field, namespaces=ns)

    assert value("Actions/Exec/Command") == str(w.pythonw)
    assert value("Actions/Exec/WorkingDirectory") == str(w.root)
    assert value("Actions/Exec/Arguments") == f'-m app --home "{w.root}" serve'
    assert value("Principals/Principal/UserId") == w.sid == value("Triggers/LogonTrigger/UserId")
    assert value("Principals/Principal/LogonType") == "InteractiveToken"
    assert value("Principals/Principal/RunLevel") == "LeastPrivilege"
    assert value("Settings/ExecutionTimeLimit") == "PT0S"
    assert value("Settings/StopIfGoingOnBatteries") == "false"
    assert service.manage("status", w.cfg) == 0
    assert service.manage("uninstall", w.cfg) == 0
    assert w.calls[-2:] == ["/End", "/Delete"]
    assert not w.xml and not w.running


def test_windows_failed_replacement_rolls_back(windows, monkeypatch):
    w = windows
    assert service.manage("install", w.cfg) == 0
    before = w.xml
    monkeypatch.setattr(service, "_healthy", lambda port: False)
    assert service.manage("install", w.cfg) == 1
    assert w.calls[-3:] == ["/End", "/Create", "/Run"]
    assert w.running and w.xml == before


def test_windows_other_task_is_untouched(windows):
    w = windows
    w.xml = service._task(w.root, w.pythonw, "S-1-5-20", service._args(w.root))
    assert service.manage("install", w.cfg) == 1
    assert service.manage("uninstall", w.cfg) == 1
    assert w.calls == ["/Query", "/Query"]
