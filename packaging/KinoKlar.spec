# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
APP_DIR = ROOT / "KinoKlar"
ASSETS_DIR = APP_DIR / "assets"

datas = [
    (str(APP_DIR / "ui.html"), "."),
    (str(ROOT / "DUAL_SUBTITLE_RULES.md"), "."),
    (str(ASSETS_DIR / "kinoklar.ico"), "assets"),
    (str(ASSETS_DIR / "kinoklar_256.png"), "assets"),
    (str(ASSETS_DIR / "kinoklar_logo.png"), "assets"),
]

excludes = [
    "tkinter",
    "_tkinter",
    "tcl",
    "tk",
    "unittest",
    "test",
    "pydoc",
    "doctest",
    "pdb",
    "xmlrpc",
    "ftplib",
    "imaplib",
    "poplib",
    "smtplib",
    "telnetlib",
    "nntplib",
    "matplotlib",
    "numpy",
    "scipy",
    "pandas",
    "PIL",
]

a = Analysis(
    [str(APP_DIR / "app.py")],
    pathex=[str(APP_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="KinoKlar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ASSETS_DIR / "kinoklar.ico"),
    version=str(Path(SPECPATH) / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="KinoKlar",
)
