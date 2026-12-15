# -*- mode: python ; coding: utf-8 -*-
import tempfile
import zipfile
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

# 载荷打成单个 zip 再进 onefile：避免解包/清理 900+ 个小文件拖慢启动与退出
_zip_dir = Path(tempfile.mkdtemp(prefix="pojia_build_"))
PAYLOAD_ZIP = _zip_dir / "payloads.zip"
if PAYLOAD_ZIP.exists():
    PAYLOAD_ZIP.unlink()
_payload_src = SRC / "payloads"
with zipfile.ZipFile(str(PAYLOAD_ZIP), "w", zipfile.ZIP_DEFLATED) as zf:
    for f in sorted(_payload_src.rglob("*")):
        if f.is_file():
            zf.write(str(f), f.relative_to(_payload_src).as_posix())

datas = [(str(SRC / name), ".") for name in FILES]
datas.append((str(PAYLOAD_ZIP), "."))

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
        "zipfile",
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
