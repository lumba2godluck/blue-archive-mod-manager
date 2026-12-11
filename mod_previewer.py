"""Preview a mod: extracts the textures and Spine data with UnityPy and assembles the character inside the app
(spine_renderer.py). Java and a third-party viewer are no longer needed; an optional Skeleton Viewer (.jar) can still
be opened for the animation."""
from __future__ import annotations

import gc
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict

from config_manager import app_dir
from mod_engine import EngineError, ModEngine, base_key, describe
from spine_renderer import SpineError, render_folder


def character_key(name: str) -> str:
    """Textures and skeleton data live in separate bundles (-textures / -textassets), so group by character."""
    return describe(name) or base_key(name)


def safe_folder(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .") or "mod"


def text_filename(name: str, raw: bytes) -> str:
    """File name for a TextAsset: .skel / .json / .atlas, decided from the name or, if missing, from the content."""
    low = name.lower()
    for suf in (".bytes", ".txt"):
        if low.endswith(suf):
            name, low = name[:-len(suf)], low[:-len(suf)]
    if low.endswith((".skel", ".atlas", ".json")):
        return name
    head = raw[:400]
    if b"size:" in head or b"filter:" in head or b"format:" in head:
        return name + ".atlas"
    return name + (".json" if raw.lstrip()[:1] == b"{" else ".skel")


class ModPreviewer:
    def __init__(self, engine: ModEngine, log):
        self.engine = engine
        self.log = log

    @staticmethod
    def _extract(path: Path, into: Dict[tuple, object]) -> None:
        """Add the textures (as images) and text assets (as bytes) of a bundle to `into`."""
        try:
            import UnityPy
        except ImportError:
            raise EngineError("UnityPy is not installed. Run: pip install UnityPy")
        # Read the file into memory ourselves: UnityPy keeps a path-opened file handle until garbage collection, and on
        # Windows a file with an open handle cannot be overwritten later by Apply Changes ("Access denied").
        with open(path, "rb") as fh:
            raw = fh.read()
        env = UnityPy.load(raw)
        try:
            for obj in env.objects:
                kind = obj.type.name
                if kind not in ("Texture2D", "TextAsset"):
                    continue
                data = obj.read()
                name = getattr(data, "m_Name", None) or getattr(data, "name", None)
                if not name:
                    continue
                if kind == "Texture2D":
                    into[(kind, name)] = data.image.copy()
                else:
                    script = data.m_Script
                    into[(kind, name)] = script.encode("utf-8", "surrogateescape") if isinstance(script, str) else bytes(script)
        finally:
            del env
            gc.collect()

    def _prepare(self, rel: str):
        """Extract the original + mod files of the character into preview_cache/<character>/. Returns (folder, name)."""
        eng = self.engine
        name = Path(rel).name
        key = character_key(name)
        selected = eng.mods_dir / rel
        if not selected.is_file():
            raise EngineError(f"Mod file not found: {rel}")
        assets: Dict[tuple, object] = {}
        with eng.lock:
            # 1) the original pieces of this character (backup if the game file is currently modded)
            try:
                found = [f for files in eng._get_index().values() for f in files if character_key(f.name) == key]
                # oldest first, so the newest game version wins
                for f in sorted(found, key=lambda p: (eng._date_of(p.name), p.name)):
                    backup = eng._backup_path(f)
                    self._extract(backup if backup.exists() else f, assets)
            except EngineError as exc:
                self.log(f"Preview without original game files: {exc}", "warn")
            # 2) the mod files of this character from the same folder on top; the selected one goes last
            mods = sorted(p for p in selected.parent.iterdir()
                          if p.is_file() and p.suffix.lower() == eng.ext and character_key(p.name) == key)
            for p in sorted(mods, key=lambda p: p == selected):
                self._extract(p, assets)
        if not assets:
            raise EngineError(f"{name}: nothing to preview (no textures or skeleton data found).")

        out = app_dir() / "preview_cache" / safe_folder(describe(name).split(" · ")[-1] or "mod")
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True, exist_ok=True)
        textures = 0
        for (kind, aname), payload in assets.items():
            if kind == "Texture2D":
                payload.save(out / f"{aname}.png")
                textures += 1
            else:
                (out / text_filename(aname, payload)).write_bytes(payload)
        if not any(out.glob("*.skel")) and not any(out.glob("*.json")):
            raise EngineError(f"No skeleton data (.skel) found for {name}. Exported: "
                              + ", ".join(p.name for p in sorted(out.iterdir())))
        self.log(f"Preview: {textures} texture(s) extracted.", "info")
        return out, name

    @staticmethod
    def _render(folder: Path, show_background: bool):
        try:
            return render_folder(folder, only_character=not show_background)
        except SpineError as exc:
            raise EngineError(str(exc))

    def build(self, rel: str):
        """Preview button: returns (folder, mod file name, PIL image of the character)."""
        out, name = self._prepare(rel)
        self.log("Preview: assembling the character...", "info")
        image = self._render(out, False)
        self.log(f"Preview ready: {image.width}x{image.height}px.", "ok")
        return out, name, image

    def render(self, folder: Path, show_background: bool):
        """Re-render an already extracted preview folder (character only, or the whole scene)."""
        return self._render(Path(folder), show_background)

    def open_viewer(self, folder: Path) -> bool:
        """Optional: open the extracted files in the user's Spine Skeleton Viewer (.jar), for the animation."""
        eng = self.engine
        jar = Path(eng.cfg.skeleton_viewer_jar.strip()) if eng.cfg.skeleton_viewer_jar.strip() else None
        if not jar or not jar.is_file():
            raise EngineError("Set the Skeleton Viewer (.jar) in Settings first.")
        out = Path(folder)
        name = out.name
        textures = len(list(out.glob("*.png")))
        skels = sorted(list(out.glob("*.skel")) + list(out.glob("*.json")))
        if not skels:
            raise EngineError(f"No skeleton data found in {name}.")
        skel = skels[0]
        atlas = skel.with_suffix(".atlas")  # the viewer looks for an atlas with the same name
        if not atlas.exists():
            others = sorted(out.glob("*.atlas"))
            if others:
                shutil.copyfile(others[0], atlas)
            else:
                self.log("No atlas found: the viewer will show white squares instead of images.", "warn")
        self.log(f"Preview: {textures} texture(s), {skel.name} -> opening Skeleton Viewer...", "info")
        viewer_log = out / "viewer.log"
        try:
            with viewer_log.open("wb") as fo:
                proc = subprocess.Popen(["java", "-jar", str(jar), str(skel)], cwd=str(out), stdout=fo,
                                        stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise EngineError("Java was not found. Install Java 9 or newer (check that 'java' works in Command Prompt).")
        try:
            code = proc.wait(timeout=3)  # a wrong .jar or an old Java fails right away
        except subprocess.TimeoutExpired:
            return True  # still running: the viewer is open
        if code:
            tail = viewer_log.read_text(errors="replace").strip().splitlines()[-3:]
            raise EngineError(f"Skeleton Viewer closed with error {code}: " + " | ".join(tail))
        return True