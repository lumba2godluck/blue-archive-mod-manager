"""Tells whether a mod bundle was built for the PC (Steam) game or for a mobile platform (Android / iOS).

A bundle made for Android cannot be used by the Steam version of the game: it has to be converted first.
Two signs are read from the bundle: the build target stored in the file, and the texture formats (ASTC / ETC / PVRTC are
mobile formats; the PC game uses RGBA32 / DXT / BC7). Results are cached in platform_cache.json (keyed by size + date).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from config_manager import app_dir

CACHE_PATH = app_dir() / "platform_cache.json"

# Unity BuildTarget values
_PC_TARGETS = {5: "Windows", 19: "Windows"}
_MOBILE_TARGETS = {13: "Android", 9: "iOS"}
_OTHER_TARGETS = {2: "macOS", 20: "WebGL", 24: "Linux", 25: "Linux"}
# Unity TextureFormat values: PVRTC 30-33, ETC 34, EAC 41-44, ETC2 45-47, ASTC 48-59, crunched ETC 64-65, ASTC HDR 66-71
_MOBILE_FORMATS = set(range(30, 35)) | set(range(41, 60)) | {64, 65} | set(range(66, 72))
_FORMAT_NAMES = {30: "PVRTC", 31: "PVRTC", 32: "PVRTC", 33: "PVRTC", 34: "ETC", 45: "ETC2", 46: "ETC2", 47: "ETC2"}


def format_name(fmt: int) -> str:
    if fmt in _FORMAT_NAMES:
        return _FORMAT_NAMES[fmt]
    if 48 <= fmt <= 59 or 66 <= fmt <= 71:
        return "ASTC"
    if 41 <= fmt <= 44:
        return "EAC"
    return f"format {fmt}"


def classify(targets: set, formats: set) -> Tuple[str, str]:
    """-> (verdict, reason). verdict: 'pc', 'mobile' or 'unknown'."""
    mobile_targets = sorted({_MOBILE_TARGETS[t] for t in targets if t in _MOBILE_TARGETS})
    mobile_fmt = sorted({format_name(f) for f in formats if f in _MOBILE_FORMATS})
    if mobile_targets:
        reason = "built for " + "/".join(mobile_targets)
        if mobile_fmt:
            reason += "; mobile texture format (" + ", ".join(mobile_fmt) + ")"
        return "mobile", reason
    if any(t in _PC_TARGETS for t in targets):
        return "pc", "built for Windows" + (f" (textures: {', '.join(mobile_fmt)})" if mobile_fmt else "")
    if mobile_fmt:
        return "mobile", "mobile texture format (" + ", ".join(mobile_fmt) + ")"
    return "unknown", "platform not recognised"


def inspect_bundle(path: Path) -> Tuple[str, str]:
    """Read a bundle and classify it. Reads the file into memory first, so no file handle stays open."""
    import UnityPy
    raw = Path(path).read_bytes()
    env = UnityPy.load(raw)
    targets: set = set()
    formats: set = set()
    try:
        for obj in env.objects:
            try:
                targets.add(int(obj.assets_file.target_platform))
            except Exception:  # noqa: BLE001
                pass
            if obj.type.name == "Texture2D":
                try:
                    formats.add(int(obj.read().m_TextureFormat))
                except Exception:  # noqa: BLE001
                    pass
    finally:
        del env
    return classify(targets, formats)


class PlatformChecker:
    def __init__(self, path: Path = CACHE_PATH, log: Optional[Callable[[str, str], None]] = None):
        self.path = Path(path)
        self.log = log or (lambda msg, level="info": None)
        self.cache: Dict[str, dict] = {}

    def load(self) -> None:
        try:
            self.cache = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.cache = {}

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps(self.cache, indent=0), encoding="utf-8")
        except OSError as exc:
            self.log(f"Could not save platform_cache.json: {exc}", "warn")

    @staticmethod
    def _stamp(p: Path) -> Optional[Tuple[int, int]]:
        try:
            st = p.stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None

    def _entry(self, p: Path) -> Optional[dict]:
        e, stamp = self.cache.get(str(p)), self._stamp(p)
        return e if e and stamp and (e["size"], e["mtime"]) == stamp else None

    def known(self, p: Path) -> Optional[Tuple[str, str]]:
        """Cached result for the file, or None if it was not scanned yet (or changed since)."""
        e = self._entry(p)
        return (e["verdict"], e["reason"]) if e else None

    def is_mobile(self, p: Path) -> bool:
        r = self.known(p)
        return bool(r and r[0] == "mobile")

    def reason(self, p: Path) -> str:
        r = self.known(p)
        return r[1] if r else ""

    def pending(self, paths: List[Path]) -> List[Path]:
        return [p for p in paths if self._entry(p) is None and self._stamp(p)]

    def scan(self, paths: List[Path]) -> List[Path]:
        """Scan the files that are not cached yet (slow: run it in a background thread). Returns the mobile ones found."""
        found: List[Path] = []
        for p in self.pending(paths):
            stamp = self._stamp(p)
            try:
                verdict, reason = inspect_bundle(p)
            except Exception as exc:  # noqa: BLE001
                verdict, reason = "unknown", f"could not read ({type(exc).__name__})"
            if stamp:
                self.cache[str(p)] = {"size": stamp[0], "mtime": stamp[1], "verdict": verdict, "reason": reason}
            if verdict == "mobile":
                found.append(p)
        self.save()
        return found
