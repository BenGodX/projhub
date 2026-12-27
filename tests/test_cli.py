"""Exercise the console entry point without opening sockets, browsers or login services."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from app import cli
from app.config import load_settings


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    user = root / "测试用户"
    user.mkdir()
    home = root / "面板 data"
    for key, value in {
        "HOME": user,
        "USERPROFILE": user,
        "APPDATA": user / "AppData/Roaming",
        "LOCALAPPDATA": user / "AppData/Local",
        "ANDROID_HOME": user / "SDK",
        "PROJHUB_HOME": home,
    }.items():
        monkeypatch.setenv(key, str(value))
    for key in ("PROJHUB_PORT", "PROJHUB_INTERVAL_HOURS", "PROJHUB_GITHUB_CHECK"):
        monkeypatch.delenv(key, raising=False)

    # No fallback to the developer's disks, browser or system service manager.
    env = SimpleNamespace(
        home=home,
        user=user,
        answers=Mock(side_effect=AssertionError("unexpected prompt")),
        drives=Mock(return_value=[]),
        create=Mock(),
        run=Mock(),
        timer=Mock(),
        browser=Mock(),
        manage=Mock(return_value=0),
    )
    monkeypatch.setattr("builtins.input", env.answers)
    monkeypatch.setattr(cli.volume, "detect_volumes", env.drives)
    monkeypatch.setattr("app.main.create_app", env.create)
    monkeypatch.setattr("uvicorn.run", env.run)
    monkeypatch.setattr(cli, "Timer", env.timer)
    monkeypatch.setattr(cli.webbrowser, "open", env.browser)
    monkeypatch.setattr("app.platform.service.manage", env.manage)
    return env


def test_init_defaults_detect_tools_and_keep_missing_root(sandbox, capsys):
    (sandbox.user / ".gradle").mkdir()
    (sandbox.user / "SDK").mkdir()
    sandbox.answers.side_effect = [""]
    assert cli.main(["init"]) == 0
    cfg = load_settings(sandbox.home)
    assert not cfg.needs_setup and cfg.mount is None
    assert cfg.roots == {"Projects": sandbox.user / "Projects"}
    assert not cfg.roots["Projects"].exists()
    assert "目录暂不存在" in capsys.readouterr().out
    assert cfg.toolchains == {"Gradle": sandbox.user / ".gradle", "Android SDK": sandbox.user / "SDK"}
    sandbox.drives.assert_called_once_with()
    sandbox.run.assert_not_called()


@pytest.mark.parametrize("selection", ["", "1"])
def test_init_explicit_home_multiple_roots_and_optional_archive(sandbox, selection):
    target = sandbox.user / "custom home"
    first, second = sandbox.user / "项目 A", sandbox.user / "项目 B"
    first.mkdir()
    second.mkdir()
    drive = {"mount": str(sandbox.user / "fake volume"), "label": "备份盘", "uuid": "ABCD1234"}
    sandbox.drives.return_value = [drive]
    sandbox.answers.side_effect = [f' "{first}" ; {second};{first};', selection]
    assert cli.main(["--home", str(target), "init"]) == 0
    data = yaml.safe_load((target / "config.yaml").read_bytes())
    assert data["roots"] == {"Projects": str(first), "Projects2": str(second)}
    assert data["archive"] == ({**drive, "base": "ProjHub"} if selection else None)
    assert not sandbox.home.exists()
    assert not (sandbox.user / "fake volume").exists()


def test_init_preserves_existing_config_without_prompting(sandbox, capsys):
    sandbox.home.mkdir()
    config = sandbox.home / "config.yaml"
    original = b"# local settings\nroots: {}\n"
    config.write_bytes(original)
    assert cli.main(["init"]) == 1
    assert config.read_bytes() == original
    assert "未覆盖" in capsys.readouterr().out
    sandbox.answers.assert_not_called()
    sandbox.drives.assert_not_called()


@pytest.mark.parametrize("case", ["no-root", "file", "bad-volume", "same-volume"])
def test_failed_init_never_writes_config(sandbox, case, capsys):
    project = sandbox.user / "Projects"
    if case == "file":
        project.touch()
    drive = sandbox.user if case == "same-volume" else sandbox.user / "other"
    sandbox.drives.return_value = [{"mount": str(drive), "uuid": "ABCD1234", "label": "Test"}]
    sandbox.answers.side_effect = [
        " ; " if case == "no-root" else str(project),
        "2" if case == "bad-volume" else "1",
    ]
    assert cli.main(["init"]) == 1
    assert "无法完成操作" in capsys.readouterr().err
    assert not (sandbox.home / "config.yaml").exists()


@pytest.mark.parametrize("args", [[], ["serve"]])
def test_default_serve_and_setup_guidance(sandbox, capsys, args):
    assert cli.main(args) == 0
    assert "projhub init" in capsys.readouterr().out
    cfg = load_settings(sandbox.home)
    assert cfg.needs_setup
    sandbox.create.assert_called_once_with(cfg, scheduled=True)
    sandbox.run.assert_called_once_with(
        sandbox.create.return_value, host="127.0.0.1", port=8788, proxy_headers=False, access_log=False
    )
    sandbox.timer.assert_not_called()
    sandbox.manage.assert_not_called()


def test_explicit_port_no_schedule_and_open(sandbox, monkeypatch, capsys):
    sandbox.home.mkdir()
    (sandbox.home / "config.yaml").write_bytes(b"roots: {}\n")
    monkeypatch.setenv("PROJHUB_PORT", "8888")
    args = ["serve", "--host", "127.0.0.1", "--port", "8790", "--no-schedule", "--open"]
    assert cli.main(args) == 0
    assert "projhub init" not in capsys.readouterr().out
    assert sandbox.create.call_args.args[0].port == 8790
    assert sandbox.create.call_args.kwargs == {"scheduled": False}
    assert sandbox.run.call_args.kwargs["port"] == 8790
    sandbox.timer.assert_called_once_with(1, sandbox.browser, args=["http://127.0.0.1:8790/"])
    assert sandbox.timer.return_value.daemon is True
    sandbox.timer.return_value.start.assert_called_once_with()
    sandbox.browser.assert_not_called()


@pytest.mark.parametrize("port", ["1023", "65536"])
def test_bad_port_does_not_start(sandbox, capsys, port):
    assert cli.main(["serve", "--port", port, "--open"]) == 1
    assert "端口" in capsys.readouterr().err
    sandbox.run.assert_not_called()
    sandbox.timer.assert_not_called()


def test_reject_public_bind(sandbox):
    with pytest.raises(SystemExit) as error:
        cli.main(["serve", "--host", "0.0.0.0"])
    assert error.value.code == 2
    sandbox.run.assert_not_called()


@pytest.mark.parametrize("action", ["install", "status", "uninstall", "print-plist"])
def test_service_dispatch_and_exit_status(sandbox, action):
    custom = sandbox.user / "custom"
    expected = 1 if action == "status" else 0
    sandbox.manage.return_value = expected
    assert cli.main(["--home", str(custom), "service", action]) == expected
    sandbox.manage.assert_called_once_with(action, load_settings(custom))
    sandbox.run.assert_not_called()
    assert not custom.exists()


def test_invalid_yaml_reports_error_without_starting(sandbox, capsys):
    sandbox.home.mkdir()
    config = sandbox.home / "config.yaml"
    config.write_bytes(b"roots: [unterminated\n")
    assert cli.main(["serve", "--open"]) == 1
    err = capsys.readouterr().err
    assert "YAML 格式错误" in err and "Traceback" not in err
    assert "unterminated" not in err
    sandbox.create.assert_not_called()
    sandbox.timer.assert_not_called()
    sandbox.run.assert_not_called()


def test_environment_port_used_when_flag_is_absent(sandbox, monkeypatch):
    monkeypatch.setenv("PROJHUB_PORT", "8899")
    assert cli.main(["serve"]) == 0
    assert sandbox.create.call_args.args[0].port == 8899
    assert sandbox.run.call_args.kwargs["port"] == 8899


def test_uninstall_with_invalid_config(sandbox):
    sandbox.home.mkdir()
    (sandbox.home / "config.yaml").write_bytes(b"roots: [unterminated\n")
    sandbox.manage.return_value = 0
    assert cli.main(["service", "uninstall"]) == 0
    action, cfg = sandbox.manage.call_args.args
    assert action == "uninstall" and cfg.db.parent.parent == sandbox.home
