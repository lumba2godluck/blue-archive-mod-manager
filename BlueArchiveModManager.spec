# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Blue Archive Mod Manager (used by build.bat)
import importlib.util
import os
import re
import sys
from importlib.metadata import PackageNotFoundError, requires

sys.setrecursionlimit(sys.getrecursionlimit() * 5)  # UnityPy has a deep import tree

from PyInstaller.utils.hooks import collect_all

datas, binaries = [], []
# our own modules: every .py next to this spec (except main.py) is bundled, so a new module is never forgotten
hiddenimports = ["pystray._win32", "win32com.client"] + sorted(
    f[:-3] for f in os.listdir(SPECPATH) if f.endswith(".py") and f != "main.py")
print("[spec] project modules:", ", ".join(h for h in hiddenimports if not h.startswith(("pystray", "win32com"))))
# UnityPy needs fmod_toolkit (fmod.dll) even to read textures, plus its texture decoders/encoders
pkgs = ["customtkinter", "UnityPy", "fmod_toolkit", "texture2ddecoder", "etcpak", "astc_encoder", "archspec"]
try:  # also collect everything UnityPy itself depends on (data files and DLLs are not found automatically)
    for req in requires("UnityPy") or []:
        if "extra ==" in req:
            continue
        pkgs.append(re.split(r"[ ;<>=!~\[(]", req, maxsplit=1)[0].replace("-", "_"))
except PackageNotFoundError:
    pass

seen = set()
for pkg in pkgs:
    if pkg.lower() in seen:
        continue
    seen.add(pkg.lower())
    if importlib.util.find_spec(pkg) is None:
        print(f"[spec] package not installed, skipping: {pkg}")
        continue
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

HERE = SPECPATH  # folder of this .spec file (set by PyInstaller), so the build works from any directory
ICON = os.path.join(HERE, "icon.ico")
has_icon = os.path.exists(ICON)
if has_icon:
    datas.append((ICON, "."))
NAMES = os.path.join(HERE, "character_names.json")  # built-in copy of the character names (used until "Update names")
if os.path.exists(NAMES):
    datas.append((NAMES, "."))
else:
    print("[spec] character_names.json not found next to the spec: names will not be built in")

a = Analysis(
    [os.path.join(HERE, "main.py")],
    pathex=[HERE],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "pandas", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="BlueArchiveModManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=False,  # the Steam library is normally user-writable; run as admin manually if needed
    icon=ICON if has_icon else None,
)
