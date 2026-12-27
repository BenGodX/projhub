"""Local CLI, shared by the console entry point and per-user login jobs."""

import argparse
import os
import sys
import webbrowser
from dataclasses import replace
from pathlib import Path
from threading import Timer

import yaml

from app.platform import fs, volume


def toolchains():
    home = Path.home()
    candidates = {
        "Gradle": home / ".gradle",
        "Maven": home / ".m2/repository",
        "NuGet": home / ".nuget/packages",
        "Rust": home / ".cargo/registry",
        "Android AVD": home / ".android/avd",
        "Android SDK": Path(
            os.getenv("ANDROID_HOME")
            or (
                Path(os.getenv("LOCALAPPDATA", home / "AppData/Local")) / "Android/Sdk"
                if fs.WIN
                else home / "Library/Android/sdk"
            )
        ),
    }
    if not fs.WIN:
        candidates["Xcode DerivedData"] = home / "Library/Developer/Xcode/DerivedData"
    return {
        name: str(p)
        for name, p in candidates.items()
        if p.is_absolute() and p.is_dir() and not fs.is_link(p)
    }


def initialize(home):
    target = home / "config.yaml"
    if os.path.lexists(target):
        print(f"已有配置，未覆盖 {target}")
        return 1
    print(f"ProjHub · {sys.platform} · 仅检测目录和卷信息")
    value = input("项目目录（多个绝对路径用分号分隔，默认 ~/Projects）> ").strip() or "~/Projects"
    paths = list(
        dict.fromkeys(
            fs.validate_root(Path(s.strip().strip('"'))) for s in value.split(";") if s.strip()
        )
    )
    if not paths:
        raise ValueError("请填写至少一个项目目录")
    roots = {}
    for i, path in enumerate(paths, 1):
        if path.exists() and not path.is_dir():
            raise ValueError("项目路径必须是目录")
        if not path.exists():
            print(f"目录暂不存在，创建后可扫描 {path}")
        roots["Projects" if i == 1 else f"Projects{i}"] = str(path)
    tools = toolchains()
    print("检测到的工具链", "、".join(tools) or "无")
    drives = volume.detect_volumes()
    archive = None
    if drives:
        for i, info in enumerate(drives, 1):
            print(i, info["mount"], info["label"], info["uuid"])
        number = int(input("外置归档盘编号（留空跳过）> ").strip() or "0")
        if not 0 <= number <= len(drives):
            raise ValueError("归档盘编号无效")
        if number:
            drive = drives[number - 1]
            if any(path.is_relative_to(Path(drive["mount"])) for path in paths):
                raise ValueError("请勿在扫描卷上设置归档目录")
            archive = dict(
                mount=str(drive["mount"]),
                uuid=str(drive["uuid"]),
                label=drive["label"] or "外置归档盘",
                base="ProjHub",
            )
    data = dict(
        roots=roots,
        toolchains=tools,
        archive=archive,
        secret_ignore_paths=[],
        ignore_dirs=[".Trash", ".cache", ".idea", ".vscode", ".svn"],
    )
    fs.mkdir(home, parents=True, exist_ok=True)
    with fs.open_file(target, "xb") as f:
        f.write(yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode())
    print(f"已保存 {target}，运行 projhub serve --open 或重启登录服务。")
    return 0


def serve(cfg, args):
    import uvicorn

    from app.main import create_app

    port = getattr(args, "port", None)
    if port is not None:
        if not 1024 <= port <= 65535:
            raise ValueError("端口需在 1024 到 65535 之间")
        cfg = replace(cfg, port=port)
    if cfg.needs_setup:
        print("首次使用请运行 projhub init 生成 config.yaml，重启服务后开始扫描。")
    web = create_app(cfg, scheduled=not getattr(args, "no_schedule", False))
    if getattr(args, "open", False):
        opener = Timer(1, webbrowser.open, args=[f"http://127.0.0.1:{cfg.port}/"])
        opener.daemon = True
        opener.start()
    uvicorn.run(web, host="127.0.0.1", port=cfg.port, proxy_headers=False, access_log=False)
    return 0


def main(argv=None):
    # pythonw.exe does not provide a console for Uvicorn's logging handlers.
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    parser = argparse.ArgumentParser(prog="projhub")
    parser.add_argument("--home", type=Path, help="配置和数据目录")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("init", help="交互生成本地配置")
    server = sub.add_parser("serve", help="启动本地仪表盘")
    server.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    server.add_argument("--port", type=int)
    server.add_argument("--no-schedule", action="store_true")
    server.add_argument("--open", action="store_true")
    service = sub.add_parser("service", help="管理当前用户的登录服务")
    service.add_argument("action", choices=["install", "uninstall", "status", "print-plist"])
    args = parser.parse_args(argv)
    try:
        if args.home:
            os.environ["PROJHUB_HOME"] = str(args.home.expanduser().absolute())
        from app.config import BASE, load_settings

        home = fs.assert_safe(Path(os.getenv("PROJHUB_HOME") or BASE).expanduser().absolute())
        if args.command == "init":
            return initialize(home)
        try:
            cfg = load_settings(home)
        except (OSError, ValueError, TypeError, RuntimeError, yaml.YAMLError):
            if args.command != "service" or args.action != "uninstall":
                raise
            # A broken YAML file must not trap the user in a login loop.
            from app.config import Settings

            cfg = Settings({}, None, "", Path("ProjHub"), {}, {}, set(), 8, home / "data/projhub.db")
        if args.command == "service":
            from app.platform.service import manage

            return manage(args.action, cfg)
        return serve(cfg, args)
    except (OSError, ValueError, TypeError, RuntimeError, EOFError, yaml.YAMLError) as error:
        detail = "YAML 格式错误" if isinstance(error, yaml.YAMLError) else str(error)
        print("ProjHub 无法完成操作，请核对目录、权限和 config.yaml。", detail, file=sys.stderr)
        return 1
