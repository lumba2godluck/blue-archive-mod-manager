"""Keeps the mods folder tidy: one folder per character, named like in the mod list ("Hasumi (Track)").

The home and spr files of a character (ch0190_home, ch0190_spr, ...) all go to the same folder. If the character has no
known name yet, the folder is named after its code (CH0190). If a different mod with the same file names is already in
that folder, the new files go to "<name> (2)", "<name> (3)", ... so nothing is overwritten.
"""
from __future__ import annotations

import re
import shutil
from collections import OrderedDict
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional, Set

from mod_engine import ModEngine, describe

_CODE_RE = re.compile(r"(?:ch|np)\d{4}")
_BAD = re.compile(r'[<>:"/\\|?*]+')


def safe_name(name: str) -> str:
    return _BAD.sub("_", name).strip(" .")


def character_code(filename: str) -> Optional[str]:
    """'...spinecharacters-ch0190_home-...' -> 'ch0190'."""
    spine = describe(filename).split(" · ")[-1].lower()
    m = _CODE_RE.search(spine) or _CODE_RE.search(filename.lower())
    return m.group(0) if m else None


def folder_name(names, filename: str) -> Optional[str]:
    """Folder for the character of a mod file: its readable name, else its code (CH0190). None if the character is unknown.
    Works for 'ch0190_home' / 'np0109_spr' and for the older names too ('aru_home', 'hoshino_swimsuit_spr')."""
    spine = describe(filename).split(" · ")[-1]
    if names is not None and getattr(names, "table", None) and spine:
        nice = names.lookup(spine)
        if nice:
            return safe_name(nice) or None
    code = character_code(filename)
    return code.upper() if code else None


def names_ready(names, log: Callable = lambda *a, **k: None) -> bool:
    """True if character names are loaded. Tries to read character_names.json again; otherwise warns with the path it looked at."""
    if names is not None and not getattr(names, "table", None) and hasattr(names, "load"):
        try:
            names.load()
        except Exception:  # noqa: BLE001
            pass
    if names is not None and getattr(names, "table", None):
        return True
    where = f" Looked for: {names.path}" if names is not None and hasattr(names, "path") else ""
    log("No character names are loaded, so folders are named by code (for example CH0137)." + where +
        " Put character_names.json there or click Settings > Update names, then click Organize to rename the folders.", "warn")
    return False


def hint_unknown(names, base: str, log: Callable, seen: Set[str]) -> None:
    """A folder named by code (CH0400) means the code has no name yet: tell the user how to add one (once per code)."""
    if base in seen or not re.fullmatch(r"(?:CH|NP)\d{4}", base):
        return
    seen.add(base)
    if names is not None and getattr(names, "table", None):
        log(f"No name for {base} yet. Add it in Settings > Character Names > Add name, then click Organize to rename the folder.", "info")


def pick_folder(mods_dir: Path, base: str, filenames: Iterable[str], free: Set[Path] = frozenset()) -> Path:
    """First of 'base', 'base (2)', ... where none of the files would overwrite another file (`free` paths may be replaced)."""
    filenames = list(filenames)
    n = 1
    while True:
        cand = mods_dir / (base if n == 1 else f"{base} ({n})")
        if not any((cand / f).exists() and (cand / f) not in free for f in filenames):
            return cand
        n += 1


def _already_placed(parent_rel: str, base: str) -> bool:
    return bool(re.fullmatch(re.escape(base) + r"( \(\d+\))?", parent_rel, re.IGNORECASE))


def prune_empty(mods_dir: Path, start: Path) -> None:
    """Remove `start` and its parents while they are empty folders (never the mods folder itself)."""
    p = Path(start)
    mods_dir = Path(mods_dir)
    while p != mods_dir and mods_dir in p.parents:
        try:
            p.rmdir()
        except OSError:
            break
        p = p.parent


def relocate(engine: ModEngine, names, rels: Iterable[str], log: Callable = lambda *a, **k: None) -> Dict[str, str]:
    """Move mod files (paths relative to mods_dir) into their character folder.
    Files of one source folder and one character stay together. Returns {old rel: new rel} for the files that moved.
    Mods that are switched on keep working: their path in config.json is updated."""
    eng = engine
    moved: Dict[str, str] = {}
    names_ready(names, log)
    unknown: Set[str] = set()
    with eng.lock:
        units: "OrderedDict[tuple, List[str]]" = OrderedDict()
        for rel in rels:
            if not (eng.mods_dir / rel).is_file():
                continue
            base = folder_name(names, Path(rel).name)
            parent = PurePosixPath(rel).parent.as_posix()
            if not base or _already_placed(parent, base):
                continue
            hint_unknown(names, base, log, unknown)
            units.setdefault((parent, base), []).append(rel)
        for (parent, base), group in units.items():
            dest = pick_folder(eng.mods_dir, base, [Path(r).name for r in group], {eng.mods_dir / r for r in group})
            if dest.name != base:
                log(f"A different mod with the same file names is already in '{base}': using '{dest.name}'.", "warn")
            dest.mkdir(parents=True, exist_ok=True)
            for r in group:
                src, tgt = eng.mods_dir / r, dest / Path(r).name
                try:
                    shutil.move(str(src), str(tgt))
                except OSError as exc:
                    log(f"Could not move {Path(r).name}: {exc}", "error")
                    continue
                moved[r] = tgt.relative_to(eng.mods_dir).as_posix()
            prune_empty(eng.mods_dir, eng.mods_dir / parent)
        if moved:
            eng.cfg.enabled_mods = [moved.get(r, r) for r in eng.cfg.enabled_mods]
            eng.cfgm.save()
    return moved


def organize_all(engine: ModEngine, names, log: Callable = lambda *a, **k: None) -> Dict[str, str]:
    """Move every mod file that is not in its character folder yet."""
    with engine.lock:
        rels = [p.relative_to(engine.mods_dir).as_posix() for p in sorted(engine.mods_dir.rglob("*"))
                if p.is_file() and p.suffix.lower() == engine.ext]
        moved = relocate(engine, names, rels, log)
    log(f"Organize finished: {len(moved)} file(s) moved into character folders.", "ok" if moved else "info")
    return moved
