#!/usr/bin/env python3
"""One-command launcher & environment doctor for SelfMediaWorkbench."""
import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
APP_DIR = REPO_ROOT / "app"
EXAMPLES_DIR = REPO_ROOT / "examples"


def load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def check_env() -> dict:
    py_ok = sys.version_info >= (3, 9)
    deps = {}
    for mod in ("PIL", "numpy"):
        try:
            importlib.import_module(mod)
            deps[mod] = True
        except Exception:
            deps[mod] = False
    bins = {name: shutil.which(name) or "" for name in ("node", "ffmpeg", "ffprobe", "ego-browser", "codebuddy", "codex", "getnote")}
    return {"python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}", "py_ok": py_ok, "deps": deps, "bins": bins}


def print_doctor(report: dict) -> None:
    print("== SelfMediaWorkbench 环境自检 ==")
    print(f"[{'OK' if report['py_ok'] else 'WARN'}] Python {report['python']} (建议 >= 3.10)")
    for mod, ok in report["deps"].items():
        hint = "" if ok else "  -> pip install -r requirements.txt"
        print(f"[{'OK' if ok else 'MISSING'}] Python 包 {mod}{hint}")
    for name in ("node", "ffmpeg", "ffprobe"):
        path = report["bins"][name]
        print(f"[{'OK' if path else 'OPTIONAL'}] {name}: {path or '未安装（抽帧/采集可选）'}")
    for name in ("ego-browser", "codebuddy", "codex", "getnote"):
        path = report["bins"][name]
        print(f"[{'OK' if path else 'OPTIONAL'}] {name}: {path or '未安装（可选增强）'}")


def ensure_demo_workspace(ws: Path) -> Path:
    demo_src = EXAMPLES_DIR / "demo_workspace"
    unified = ws / "数据"
    unified.mkdir(parents=True, exist_ok=True)
    # Copy demo data + metrics into the single unified 数据/ folder
    for src_sub in ("data", "数据与复盘", "数据"):
        src_dir = demo_src / src_sub
        if not src_dir.is_dir():
            continue
        for item in src_dir.rglob("*"):
            rel = item.relative_to(src_dir)
            dst = unified / rel
            if item.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            elif not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dst)
    for sub in ("生产中", "已发布", "数据/snapshots", "数据/.ai"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    return ws


def ensure_empty_workspace(ws: Path, builder: str = "none") -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    for sub in ("生产中", "已发布", "数据/snapshots", "数据/.ai"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(APP_DIR))
    from store import initialize  # noqa: WPS433
    initialize(ws / "数据", builder=builder)
    return ws


def main() -> int:
    load_dotenv(REPO_ROOT / ".env")
    ap = argparse.ArgumentParser(description="SelfMediaWorkbench 一键启动器")
    ap.add_argument("command", nargs="?", default="run", choices=("run", "doctor"))
    ap.add_argument("--demo", action="store_true", help="使用脱敏演示工作区启动（零配置即看）")
    ap.add_argument("--workspace", default="", help="业务工作区目录（默认 ./workspace）")
    ap.add_argument("--data-root", default="", help="独立数据目录（默认 <workspace>/数据）")
    ap.add_argument("--port", type=int, default=18520, help="监听端口（默认 18520）")
    ap.add_argument("--builder", choices=("none", "openai_compat", "codebuddy", "codex", "workbuddy"), default="")
    ap.add_argument("--no-open", action="store_true", help="启动时不自动打开浏览器")
    args = ap.parse_args()

    report = check_env()
    if args.command == "doctor":
        print_doctor(report)
        return 0 if report["py_ok"] else 1

    print_doctor(report)
    if args.demo:
        ws = Path(args.workspace).expanduser().resolve() if args.workspace else (REPO_ROOT / "workspace-demo")
        ensure_demo_workspace(ws)
        data_root = Path(args.data_root).expanduser().resolve() if args.data_root else (ws / "数据")
    else:
        default_ws = REPO_ROOT / "workspace"
        if args.workspace:
            ws = Path(args.workspace).expanduser().resolve()
        elif sys.stdin.isatty() and not args.no_open and not (default_ws / "数据" / "config.json").is_file() and not (default_ws / "数据" / "workbench.db").is_file():
            print("\n== 目录确认 ==")
            print(f"代码目录：{REPO_ROOT}")
            raw_ws = input(f"工作目录（回车使用默认 {default_ws}）：").strip()
            ws = Path(raw_ws).expanduser().resolve() if raw_ws else default_ws
        else:
            ws = default_ws
        data_root = Path(args.data_root).expanduser().resolve() if args.data_root else (ws / "数据")
        if not (data_root / "config.json").is_file() and not (data_root / "workbench.db").is_file():
            ensure_empty_workspace(ws, builder=args.builder or "none")

    url = f"http://127.0.0.1:{args.port}"
    print(f"\n启动中：{url}")
    print(f"代码目录：{REPO_ROOT}")
    print(f"工作目录：{ws}")
    print(f"数据目录：{data_root}（统一数据库 workbench.db）\n")

    cmd = [
        sys.executable,
        str(APP_DIR / "server.py"),
        "--root", str(data_root),
        "--workspace", str(ws),
        "--port", str(args.port),
    ]
    if args.builder:
        cmd.extend(["--builder", args.builder])

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        return subprocess.call(cmd, env=env)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
