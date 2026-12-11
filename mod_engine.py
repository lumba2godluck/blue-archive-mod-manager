"""Mod engine for Blue Archive (Steam): scan, enable/disable, CRC fix, apply, restore, launch."""
from __future__ import annotations

import gc
import os
import re
import shutil
import stat
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from config_manager import ConfigManager
from crc_utils import file_crc32, write_with_crc

LogFn = Callable[..., None]
ROOT_GROUP = "(Root)"

_DATE_RE = re.compile(r"-\d{4}-\d{2}-\d{2}")
_DATE_FIND = re.compile(r"\d{4}-\d{2}-\d{2}")
_CRC_RE = re.compile(r"_(\d{5,})$")
_LABEL_RE = re.compile(r"assets-_mx-([^-]+)-(.+?)-_mxdependency")


class EngineError(Exception):
    pass


def match_key(name: str) -> str:
    """Name without the CRC suffix and the date, so a mod still matches after a game update.
    e.g. assets-_mx-spinecharacters-ch0356_spr-_mxdependency-textassets-2026-07-02_assets_all_625091163.bundle
      -> assets-_mx-spinecharacters-ch0356_spr-_mxdependency-textassets_assets_all"""
    s = Path(name).stem.lower()
    s = _CRC_RE.sub("", s, count=1)
    return _DATE_RE.sub("", s)


_INDEX_RE = re.compile(r"_\d{3}(?=_assets_all$)")


def base_key(name: str) -> str:
    """match_key without the split index (_000_, _001_, ...): old single-file mods and the new split files share it."""
    return _INDEX_RE.sub("", match_key(name))


def name_crc(name: str) -> Optional[int]:
    m = _CRC_RE.search(Path(name).stem)
    return int(m.group(1)) if m else None


def describe(name: str) -> str:
    m = _LABEL_RE.match(name.lower())
    return f"{m.group(1)} · {m.group(2)}" if m else ""


@dataclass
class ModItem:
    rel: str       # posix path relative to mods_dir
    name: str
    group: str
    enabled: bool
    path: Path
    label: str = ""


class ModEngine:
    def __init__(self, cfgm: ConfigManager, log: LogFn):
        self.cfgm = cfgm
        self.log = log
        self.lock = threading.RLock()
        self._index: Optional[Dict[str, List[Path]]] = None
        self._crc_cache: Dict[tuple, int] = {}

    # ---------- helpers ----------
    @property
    def cfg(self):
        return self.cfgm.cfg

    def reload(self) -> None:
        with self.lock:
            self._index = None
            self._crc_cache.clear()

    @property
    def mods_dir(self) -> Path:
        return Path(self.cfg.mods_dir)

    @property
    def backups_dir(self) -> Path:
        return Path(self.cfg.backups_dir)

    @property
    def ext(self) -> str:
        e = (self.cfg.mod_ext or ".bundle").strip().lower()
        return e if e.startswith(".") else "." + e

    def resource_root(self) -> Path:
        """<game>\\BlueArchive_Data\\StreamingAssets\\PUB\\Resource (contains GameData and Preload)."""
        exe = Path(self.cfg.game_exe.strip()) if self.cfg.game_exe.strip() else None
        if not exe or not exe.is_file():
            raise EngineError("Game Executable is not set or the file was not found (see Settings).")
        for data in (exe.parent / f"{exe.stem}_Data", exe.parent / "BlueArchive_Data"):
            root = data / "StreamingAssets" / "PUB" / "Resource"
            if root.is_dir():
                return root
        raise EngineError("Could not find BlueArchive_Data\\StreamingAssets\\PUB\\Resource next to the game "
                          "executable. Check the Game Executable path in Settings.")

    def _get_index(self, force: bool = False) -> Dict[str, List[Path]]:
        """Index of match_key -> bundle files found in the game's Resource folder."""
        if self._index is not None and not force:
            return self._index
        root = self.resource_root()
        skip = set()
        for d in (self.mods_dir, self.backups_dir):
            try:
                skip.add(d.resolve())
            except OSError:
                pass
        idx: Dict[str, List[Path]] = {}
        for dp, dn, fn in os.walk(root):
            base = Path(dp)
            keep = []
            for d in dn:
                try:
                    if (base / d).resolve() in skip:
                        continue
                except OSError:
                    pass
                keep.append(d)
            dn[:] = keep
            for f in fn:
                if f.lower().endswith(self.ext):
                    idx.setdefault(match_key(f), []).append(base / f)
        self._index = idx
        self.log(f"Game index built: {sum(len(v) for v in idx.values())} '{self.ext}' files in {root}", "info")
        return idx

    @staticmethod
    def _date_of(name: str) -> str:
        m = _DATE_FIND.search(name)
        return m.group(0) if m else ""

    def _targets(self, rel: str) -> List[Path]:
        """Game files this mod replaces: per folder (GameData / Preload) the exact name, else the newest date."""
        name = Path(rel).name
        cands = self._get_index().get(match_key(name), [])
        by_folder: Dict[Path, List[Path]] = {}
        for c in cands:
            by_folder.setdefault(c.parent, []).append(c)
        out = []
        for files in by_folder.values():
            exact = [f for f in files if f.name.lower() == name.lower()]
            out.append(exact[0] if exact else max(files, key=lambda p: (self._date_of(p.name), p.stat().st_mtime)))
        return out

    def _backup_path(self, target: Path) -> Path:
        return self.backups_dir / target.relative_to(self.resource_root())

    @staticmethod
    def _same(a: Path, b: Path) -> bool:
        try:
            sa, sb = a.stat(), b.stat()
            return sa.st_size == sb.st_size and sa.st_mtime_ns == sb.st_mtime_ns
        except OSError:
            return False

    @staticmethod
    def _make_writable(p: Path) -> None:
        try:
            if p.exists() and not os.access(p, os.W_OK):
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass

    def _crc(self, path: Path) -> int:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        v = self._crc_cache.get(key)
        if v is None:
            v = file_crc32(path)
            self._crc_cache[key] = v
        return v

    def _backup(self, target: Path) -> None:
        b = self._backup_path(target)
        if b.exists():
            return  # original already backed up and never overwritten
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, b)
        self.log(f"Backup: {target.name} -> {b}", "info")

    def _apply_one(self, src: Path, target: Path) -> bool:
        """Copy a mod over a game file (with CRC fix). Returns True if the file changed."""
        self._make_writable(target)
        if not self.cfg.crc_fix:
            if target.exists() and self._same(src, target):
                return False
            shutil.copy2(src, target)
            return True
        orig_crc = self._crc(self._backup_path(target))  # CRC of the untouched original
        needs_patch = self._crc(src) != orig_crc
        expected_size = src.stat().st_size + (4 if needs_patch else 0)
        if target.exists() and target.stat().st_size == expected_size and self._crc(target) == orig_crc:
            return False
        write_with_crc(src, target, orig_crc)
        self.log(f"CRC {'fixed' if needs_patch else 'already matched'}: {target.name} "
                 f"(original CRC {orig_crc}, CRC in file name {name_crc(target.name)})", "info")
        return True

    def _restore(self, target: Path) -> bool:
        b = self._backup_path(target)
        if not b.exists():
            return False
        if target.exists() and self._same(b, target):
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        self._make_writable(target)
        shutil.copy2(b, target)
        return True

    def _desired_map(self) -> Dict[Path, Path]:
        """target -> source of the active mod (the most recently enabled mod wins)."""
        desired: Dict[Path, Path] = {}
        for rel in self.cfg.enabled_mods:
            src = self.mods_dir / rel
            if not src.is_file():
                self.log(f"Enabled mod not found on disk: {rel}", "warn")
                continue
            for t in self._targets(rel):
                desired[t] = src
        return desired

    def _sync(self, targets: Iterable[Path]):
        desired = self._desired_map()
        root = self.resource_root()
        applied = restored = errors = 0
        def process(t: Path):
            if t in desired:
                self._backup(t)
                if self._apply_one(desired[t], t):
                    self.log(f"Apply: {desired[t].name} -> {t.relative_to(root)}", "ok")
                    return 1, 0
            elif self._restore(t):
                self.log(f"Restore: {t.name}", "ok")
                return 0, 1
            return 0, 0

        for t in sorted(set(targets)):
            try:
                try:
                    a, r = process(t)
                except PermissionError:
                    gc.collect()  # a handle left open by this process (e.g. by a preview) is released by collecting garbage
                    a, r = process(t)
                applied += a
                restored += r
            except PermissionError:
                errors += 1
                self.log(f"Access denied: {t}. Close the game, or run the Mod Manager as Administrator. "
                         f"If you just used Preview, restart the Mod Manager and try again.", "error")
            except OSError as exc:
                errors += 1
                self.log(f"Failed to process {t.name}: {exc}", "error")
        return applied, restored, errors

    # ---------- scan ----------
    def scan_mods(self) -> "OrderedDict[str, List[ModItem]]":
        with self.lock:
            self.mods_dir.mkdir(parents=True, exist_ok=True)
            enabled = set(self.cfg.enabled_mods)
            groups: "OrderedDict[str, List[ModItem]]" = OrderedDict()
            try:
                files = sorted(p for p in self.mods_dir.rglob("*") if p.is_file() and p.suffix.lower() == self.ext)
            except OSError as exc:
                raise EngineError(f"Failed to scan mods directory: {exc}")
            for p in files:
                rel = p.relative_to(self.mods_dir)
                group = rel.parent.as_posix()
                group = ROOT_GROUP if group == "." else group
                relp = rel.as_posix()
                groups.setdefault(group, []).append(ModItem(relp, p.name, group, relp in enabled, p, describe(p.name)))
            self.log(f"Scan complete: {len(files)} mods in {len(groups)} groups.", "info")
            return groups

    def _all_rels(self) -> List[str]:
        return [m.rel for items in self.scan_mods().values() for m in items]

    # ---------- enable / disable ----------
    def enable_many(self, rels: Iterable[str]) -> List[str]:
        with self.lock:
            self._get_index(force=True)
            ok = []
            for rel in rels:
                if self._targets(rel):
                    ok.append(rel)
                else:
                    self.log(f"[SKIP] {rel}: no matching game file found (check the character/bundle name).", "warn")
            self.cfg.enabled_mods = [r for r in self.cfg.enabled_mods if r not in ok] + ok
            self.cfgm.save()
            a, r, e = self._sync(t for rel in ok for t in self._targets(rel))
            self.log(f"Enable complete: {len(ok)} mods, {a} files applied, {e} errors.", "ok" if not e else "warn")
            return ok

    def disable_many(self, rels: Iterable[str]) -> bool:
        with self.lock:
            rels = set(rels)
            self._get_index(force=True)
            self.cfg.enabled_mods = [r for r in self.cfg.enabled_mods if r not in rels]
            self.cfgm.save()
            a, r, e = self._sync(t for rel in rels for t in self._targets(rel))
            self.log(f"Disable complete: {len(rels)} mods, {r} files restored, {a} replaced by another mod, {e} errors.",
                     "ok" if not e else "warn")
            return True

    def enable_mod(self, rel: str) -> bool:
        return bool(self.enable_many([rel]))

    def disable_mod(self, rel: str) -> bool:
        return self.disable_many([rel])

    def enable_all(self) -> List[str]:
        with self.lock:
            return self.enable_many(self._all_rels())

    def disable_all(self) -> bool:
        with self.lock:
            return self.disable_many(set(self._all_rels()) | set(self.cfg.enabled_mods))

    # ---------- apply / restore ----------
    def apply_enabled_mods(self) -> int:
        """Sync all game files with the list of enabled mods in config.json."""
        with self.lock:
            self._get_index(force=True)
            names = set(self._all_rels()) | set(self.cfg.enabled_mods)
            targets = [t for rel in names for t in self._targets(rel)]
            a, r, e = self._sync(targets)
            self.log(f"Apply complete: {a} applied, {r} restored, {e} errors.", "ok" if not e else "warn")
            return a

    def restore_all_original(self) -> int:
        with self.lock:
            root = self.resource_root()
            if not self.backups_dir.exists():
                self.log("Backup folder is empty, nothing to restore.", "warn")
                return 0
            n = errors = 0
            for f in self.backups_dir.rglob("*"):
                if not f.is_file():
                    continue
                t = root / f.relative_to(self.backups_dir)
                try:
                    if not (t.exists() and self._same(f, t)):
                        t.parent.mkdir(parents=True, exist_ok=True)
                        self._make_writable(t)
                        shutil.copy2(f, t)
                        n += 1
                        self.log(f"Restore: {t.name}", "ok")
                except OSError as exc:
                    errors += 1
                    self.log(f"Failed to restore {t.name}: {exc}", "error")
            self.cfg.enabled_mods = []
            self.cfgm.save()
            self.log(f"Restore Original complete: {n} files restored, {errors} errors. All mods disabled.",
                     "ok" if not errors else "warn")
            return n

    # ---------- launch ----------
    def is_game_running(self) -> bool:
        """True if a process with the game's exe name exists (e.g. a leftover background process)."""
        name = Path(self.cfg.game_exe.strip()).name
        if not name:
            return False
        try:
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=10,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            return name.lower() in out.lower()
        except (OSError, subprocess.SubprocessError):
            return False

    def launch_game(self) -> bool:
        exe = Path(self.cfg.game_exe.strip())
        if not exe.is_file():
            raise EngineError("BlueArchive.exe not found. Set it in Settings.")
        if self.is_game_running():
            raise EngineError(f"{exe.name} is already running in the background. Open Task Manager > Details, "
                              f"end {exe.name} (and any Nexon/BlackCipher process), then try again.")
        app_id = self.cfg.steam_app_id.strip()
        if app_id and hasattr(os, "startfile"):
            os.startfile(f"steam://rungameid/{app_id}")  # let Steam start the game (correct user rights)
            self.log(f"Launching through Steam (App ID {app_id}). Steam must be running and logged in.", "ok")
        else:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
            self.log(f"Game launched directly: {exe}", "ok")
        return True
