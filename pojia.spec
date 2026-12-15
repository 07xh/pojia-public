# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

ROOT = Path(SPECPATH)
SRC = ROOT / "source"
FILES = (
    "ui_tk.py",
    "海水破甲器.py",
    "wbp.py",
    "clients.json",
    "refusal.py",
    "wordshield.py",
    "selfheal.py",
    "pojia_proxy.py",
)
datas = [(str(SRC / name), ".") for name in FILES]
datas.append((str(SRC / "payloads"), "payloads"))

a = Analysis(
    [str(SRC / "app.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "tkinter",
        "tkinter.ttk",
        "tkinter.messagebox",
        "tkinter.filedialog",
        "http",
        "http.server",
        "urllib",
        "urllib.request",
        "urllib.error",
        "json",
        "argparse",
        "threading",
        "time",
        "logging",
        "re",
        "hashlib",
        "tempfile",
        "subprocess",
        "datetime",
        "dataclasses",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="海水破甲器",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
