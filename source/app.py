# -*- coding: utf-8 -*-
"""海水破甲器 · 单文件启动器（PyInstaller 入口）。

把打包在 exe 里的资源同步到 %LOCALAPPDATA%\\海水破甲器，
再启动 ui_tk；带 --popo-proxy 时只启动本地请求代理；
其余命令行参数转发给引擎 CLI（--status / --inject / --restore / --verify 等）。
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

APP_NAME = "海水破甲器"
VER = "4.1.2"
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


def merge_defaults(default, user):
    """把新版默认配置合并进用户配置：用户已有值保留，只补缺失键。"""
    if isinstance(default, dict) and isinstance(user, dict):
        merged = dict(user)
        for k, v in default.items():
            if k in user:
                merged[k] = merge_defaults(v, user[k])
            else:
                merged[k] = v
        return merged
    return user


def _copy_missing_tree(src: Path, dst: Path) -> int:
    """只补齐缺失文件，不覆盖用户已存在内容（用于非升级启动的自愈）。"""
    added = 0
    for root, _dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        out_dir = dst / rel
        out_dir.mkdir(parents=True, exist_ok=True)
        for fn in files:
            sp = Path(root) / fn
            dp = out_dir / fn
            if not dp.exists():
                shutil.copy2(sp, dp)
                added += 1
    return added


def _sync_clients(src: Path, dst: Path, need: bool) -> None:
    if not dst.exists():
        shutil.copy2(src, dst)
        return
    if not need:
        return
    try:
        default_cfg = json.loads(src.read_text(encoding="utf-8"))
    except Exception:
        return
    try:
        user_cfg = json.loads(dst.read_text(encoding="utf-8"))
    except Exception:
        return
    merged = merge_defaults(default_cfg, user_cfg)
    if merged != user_cfg:
        dst.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")


def _sync_payloads(need: bool) -> None:
    """载荷同步：打包版用单个 payloads.zip（避免 onefile 解包上千文件拖慢启动/退出），
    源码运行则回退到 payloads 目录。"""
    dst = data_dir() / "payloads"
    zpath = bundle_dir() / "payloads.zip"
    if zpath.is_file():
        try:
            with zipfile.ZipFile(zpath) as zf:
                members = [i for i in zf.infolist() if not i.is_dir()
                           and ".." not in Path(i.filename).parts]
                if need:
                    if dst.exists():
                        shutil.rmtree(dst)
                    dst.mkdir(parents=True, exist_ok=True)
                    zf.extractall(dst)
                else:
                    dst.mkdir(parents=True, exist_ok=True)
                    for info in members:
                        target = dst / info.filename
                        if target.exists():
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as fsrc, open(target, "wb") as fdst:
                            shutil.copyfileobj(fsrc, fdst)
        except Exception as ex:
            print(f"sync warn: payloads: {ex}", file=sys.stderr)
        return
    s = bundle_dir() / "payloads"
    if not s.is_dir():
        return
    try:
        if need:
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(s, dst)
        else:
            _copy_missing_tree(s, dst)
    except Exception as ex:
        print(f"sync warn: payloads: {ex}", file=sys.stderr)


def sync_resources() -> Path:
    src = bundle_dir()
    dst = data_dir()
    dst.mkdir(parents=True, exist_ok=True)
    stamp = dst / ".version"
    try:
        need = (not stamp.is_file()) or stamp.read_text(encoding="utf-8").strip() != VER
    except Exception:
        need = True
    for name in RESOURCES:
        if name == "payloads":
            _sync_payloads(need)
            continue
        s = src / name
        if not s.exists():
            continue
        d = dst / name
        try:
            if name == "clients.json":
                _sync_clients(s, d, need)
                continue
            if s.is_dir():
                if need:
                    if d.exists():
                        shutil.rmtree(d)
                    shutil.copytree(s, d)
                else:
                    _copy_missing_tree(s, d)
            elif need or not d.exists():
                shutil.copy2(s, d)
        except Exception as ex:
            print(f"sync warn: {name}: {ex}", file=sys.stderr)
    try:
        stamp.write_text(VER, encoding="utf-8")
    except Exception as ex:
        print(f"sync warn: stamp: {ex}", file=sys.stderr)
    os.environ["POJIA_HOME"] = str(dst)
    return dst


def _ensure_cli_console() -> None:
    """窗口化 exe 直接在 cmd 里跑 CLI 时，把输出接回父控制台。"""
    if os.name != "nt" or sys.stdout is not None:
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        pass


def _dbg(tag: str) -> None:
    dbg = os.environ.get("POJIA_APP_DEBUG", "").strip()
    if not dbg:
        return
    try:
        with open(dbg, "a", encoding="utf-8") as fh:
            fh.write(tag + "\n")
    except Exception:
        pass


def _run_engine_cli(dst: Path, args: list[str]) -> int:
    _dbg("enter-cli")
    mod_path = dst / "海水破甲器.py"
    spec = importlib.util.spec_from_file_location("pojia_engine_cli", str(mod_path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pojia_engine_cli"] = mod
    old = os.getcwd()
    try:
        os.chdir(str(dst))
        spec.loader.exec_module(mod)
    finally:
        os.chdir(old)
    _dbg("before-main")
    try:
        rc = int(mod.main(args) or 0)
    except SystemExit as ex:
        code = ex.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    _dbg(f"after-main rc={rc}")
    return rc


def main() -> int:
    dst = sync_resources()
    _dbg("after-sync")
    os.chdir(str(dst))
    sys.path.insert(0, str(dst))
    args = sys.argv[1:]
    if args and args[0] == "--popo-proxy":
        mod = importlib.import_module("pojia_proxy")
        return int(mod.main(args[1:]) or 0)
    if args and args[0] != "--gui":
        _ensure_cli_console()
        rc = _run_engine_cli(dst, args)
        _dbg("before-flush")
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass
        _dbg("after-flush")
        # 窗口化 onefile 进程在 CLI 返回后可能卡在退出清理，直接结束进程
        os._exit(rc)
    mod = importlib.import_module("ui_tk")
    mod.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
