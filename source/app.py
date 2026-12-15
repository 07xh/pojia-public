# -*- coding: utf-8 -*-
"""海水破甲器 · 单文件启动器（PyInstaller 入口）。

把打包在 exe 里的资源同步到 %LOCALAPPDATA%\\海水破甲器，
再启动 ui_tk；带 --popo-proxy 时只启动本地请求代理。
"""
from __future__ import annotations

import importlib
import os
import shutil
import sys
from pathlib import Path

APP_NAME = "海水破甲器"
VER = "4.1.1"
RESOURCES = (
    "ui_tk.py",
    "海水破甲器.py",
    "wbp.py",
    "clients.json",
    "refusal.py",
    "wordshield.py",
    "selfheal.py",
    "pojia_proxy.py",
    "payloads",
)


def bundle_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def data_dir() -> Path:
    override = os.environ.get("POJIA_HOME", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / APP_NAME


def sync_resources() -> Path:
    src = bundle_dir()
    dst = data_dir()
    dst.mkdir(parents=True, exist_ok=True)
    stamp = dst / ".version"
    try:
        need = (not stamp.is_file()) or stamp.read_text(encoding="utf-8").strip() != VER
    except Exception:
        need = True
    if need:
        for name in RESOURCES:
            s = src / name
            if not s.exists():
                continue
            d = dst / name
            try:
                if s.is_dir():
                    if d.exists():
                        shutil.rmtree(d)
                    shutil.copytree(s, d)
                else:
                    shutil.copy2(s, d)
            except Exception as ex:
                print(f"sync warn: {name}: {ex}", file=sys.stderr)
        try:
            stamp.write_text(VER, encoding="utf-8")
        except Exception as ex:
            print(f"sync warn: stamp: {ex}", file=sys.stderr)
    os.environ["POJIA_HOME"] = str(dst)
    return dst


def main() -> int:
    dst = sync_resources()
    os.chdir(str(dst))
    sys.path.insert(0, str(dst))
    args = sys.argv[1:]
    if args and args[0] == "--popo-proxy":
        mod = importlib.import_module("pojia_proxy")
        return int(mod.main(args[1:]) or 0)
    mod = importlib.import_module("ui_tk")
    mod.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
