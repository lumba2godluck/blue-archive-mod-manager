"""System utilities: open folder, tray, desktop shortcuts, update checker."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

APP_VERSION = "1.0.0"
GITHUB_REPO = "lumba2godluck/blue-archive-mod-manager"  # TODO: replace with your release repository
APP_NAME = "Blue Archive Mod Manager"

try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_AVAILABLE = True
except ImportError:  # pragma: no cover
    TRAY_AVAILABLE = False


def resource_path(name: str) -> Path:
    """Path to a bundled resource (works from source and from a PyInstaller build)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


def open_folder(path) -> None:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(p))  # type: ignore[attr-defined]
    except AttributeError:
        subprocess.Popen(["explorer", str(p)])


# ---------------- System tray ----------------
def _make_icon(size: int = 64):
    ico = resource_path("icon.ico")
    if ico.exists():
        try:
            return Image.open(ico).convert("RGBA")
        except Exception:
            pass  # fall back to the generated icon
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, size - 2, size - 2), radius=14, fill=(15, 23, 42, 255), outline=(20, 184, 166, 255), width=3)
    c = size // 2
    d.polygon([(c, 12), (c + 7, c - 7), (size - 12, c), (c + 7, c + 7), (c, size - 12), (c - 7, c + 7), (12, c), (c - 7, c - 7)],
              fill=(34, 211, 238, 255))
    return img


class TrayController:
    def __init__(self, on_show: Callable, on_launch: Callable, on_exit: Callable):
        self.on_show, self.on_launch, self.on_exit = on_show, on_launch, on_exit
        self.icon: Optional["pystray.Icon"] = None

    def start(self) -> None:
        if not TRAY_AVAILABLE or self.icon:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Show Window", lambda *_: self.on_show(), default=True),
            pystray.MenuItem("Launch Game", lambda *_: self.on_launch()),
            pystray.MenuItem("Exit", lambda *_: self.on_exit()),
        )
        self.icon = pystray.Icon("blue_archive_mm", _make_icon(), APP_NAME, menu)
        self.icon.run_detached()

    def stop(self) -> None:
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None


# ---------------- Desktop shortcuts ----------------
def _launch_command(extra_args: str = ""):
    if getattr(sys, "frozen", False):
        return sys.executable, extra_args.strip(), str(Path(sys.executable).parent)
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else Path(__file__).with_name("main.py")
    if script.name != "main.py":
        script = Path(__file__).with_name("main.py")
    return exe, f'"{script}" {extra_args}'.strip(), str(script.parent)


def create_shortcut(name: str, direct_launch: bool = False) -> Path:
    """Create a .lnk on the Desktop. direct_launch=True adds the --launch-game argument."""
    target, args, workdir = _launch_command("--launch-game" if direct_launch else "")
    try:
        import win32com.client  # type: ignore
        shell = win32com.client.Dispatch("WScript.Shell")
        desktop = Path(shell.SpecialFolders("Desktop"))
        lnk = desktop / f"{name}.lnk"
        sc = shell.CreateShortCut(str(lnk))
        sc.Targetpath, sc.Arguments, sc.WorkingDirectory = target, args, workdir
        ico = resource_path("icon.ico")
        sc.IconLocation = target if getattr(sys, "frozen", False) or not ico.exists() else str(ico)
        sc.Description = APP_NAME
        sc.save()
        return lnk
    except ImportError:
        import winshell  # type: ignore
        lnk = Path(winshell.desktop()) / f"{name}.lnk"
        winshell.CreateShortcut(Path=str(lnk), Target=target, Arguments=args, StartIn=workdir, Icon=(target, 0))
        return lnk


# ---------------- Update checker ----------------
def _ver(tag: str):
    return tuple(int(x) for x in re.findall(r"\d+", tag)[:4]) or (0,)


def check_for_updates(include_beta: bool, current: str = APP_VERSION, repo: str = GITHUB_REPO, timeout: int = 10) -> dict:
    url = f"https://api.github.com/repos/{repo}/releases?per_page=15"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "BlueArchiveModManager"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"GitHub API error {exc.code} (check GITHUB_REPO in system_utils.py).")
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Could not connect to GitHub: {exc}")
    best = None
    for rel in data:
        if rel.get("draft") or (rel.get("prerelease") and not include_beta):
            continue
        v = _ver(rel.get("tag_name", ""))
        if best is None or v > best[0]:
            best = (v, rel)
    if not best:
        return {"available": False, "latest": None, "url": None, "notes": ""}
    rel = best[1]
    return {"available": best[0] > _ver(current), "latest": rel.get("tag_name"), "url": rel.get("html_url"),
            "notes": rel.get("body") or "", "prerelease": bool(rel.get("prerelease"))}
