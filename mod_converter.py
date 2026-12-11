"""Convert mods built for Android to the PC (Steam) format. Requires UnityPy.

An Android bundle cannot be used by the Steam game: it is built for another platform and its textures are mobile
formats (ASTC / ETC). The converter takes the skeleton, atlas and textures out of the mod and puts them into a copy of
the original PC bundle of the game, so the result has the PC platform and PC (RGBA32) textures.
The converted files go into the character's folder inside the mods folder (e.g. "Hasumi (Track)") and keep the game's
file names. The Android originals are removed once their PC version exists.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from mod_engine import EngineError, ModEngine, base_key, describe
from mod_organizer import folder_name, hint_unknown, names_ready, pick_folder, prune_empty

SUPPORTED = ("Texture2D", "TextAsset")


def _load(source):
    try:
        import UnityPy
    except ImportError:
        raise EngineError("UnityPy is not installed. Run: pip install UnityPy")
    # read into memory first: no file handle stays open (the game file may be replaced right afterwards)
    return UnityPy.load(Path(source).read_bytes() if isinstance(source, (str, Path)) else source)


def _assets(env, log: Callable) -> Dict[tuple, object]:
    out: Dict[tuple, object] = {}
    for obj in env.objects:
        kind = obj.type.name
        if kind not in SUPPORTED:
            continue
        try:
            data = obj.read()
            name = getattr(data, "m_Name", None) or getattr(data, "name", None)
        except Exception as exc:  # noqa: BLE001
            log(f"Could not read a {kind}: {exc}", "warn")
            continue
        if name:
            out[(kind, name)] = obj
    return out


def _copy_texture(game_obj, mod_obj) -> None:
    """Mod texture (any format, e.g. ASTC) -> the game's texture object, stored in the game's own PC format."""
    g, m = game_obj.read(), mod_obj.read()
    img = m.image
    g.set_image(img)
    g.save()


def _copy_text(game_obj, mod_obj) -> None:
    g, m = game_obj.read(), mod_obj.read()
    g.m_Script = m.m_Script
    g.save()


def _save_bundle(env) -> bytes:
    try:
        return env.file.save(packer="original")
    except Exception:  # noqa: BLE001
        return env.file.save(packer="lz4")


def convert_bundle(mod_path: Path, game_path: Path, log: Callable = lambda *a, **k: None):
    """Build the PC version of one mod bundle on top of one original game bundle.
    Returns (bytes, replaced, skipped_names), or None when the mod has nothing for this game bundle."""
    mod_assets = _assets(_load(mod_path), log)
    env = _load(game_path)
    game_assets = _assets(env, log)
    hits = [k for k in game_assets if k in mod_assets]
    if not hits:
        return None
    done = []
    for k in hits:
        try:
            (_copy_texture if k[0] == "Texture2D" else _copy_text)(game_assets[k], mod_assets[k])
            done.append(k)
        except Exception as exc:  # noqa: BLE001
            log(f"  failed to convert {k[0]} '{k[1]}': {exc}", "error")
            raise EngineError(f"Could not convert {k[0]} '{k[1]}': {exc}")
    return _save_bundle(env), done


class ModConverter:
    def __init__(self, engine: ModEngine, log, names=None):
        self.engine = engine
        self.log = log
        self.names = names  # CharacterNames: readable folder names ("Hasumi (Track)")

    def _original_source(self, files: List[Path]) -> Path:
        """Prefer the backed-up original (the game file may currently contain a mod)."""
        for f in files:
            b = self.engine._backup_path(f)
            if b.exists():
                return b
        return files[0]

    def convert_files(self, rels: List[str]) -> Dict[str, List[str]]:
        """Convert Android mod files (paths relative to mods_dir) and delete the originals that were converted.
        The PC files go into the character's folder. Returns {original rel: [new rels]} for the converted files."""
        eng = self.engine
        results: Dict[str, List[str]] = {}
        names_ready(self.names, self.log)
        with eng.lock, tempfile.TemporaryDirectory(prefix="bamm_convert_") as tmp:
            idx = eng._get_index(force=True)
            by_base: Dict[str, Dict[str, List[Path]]] = {}
            for files in idx.values():
                for f in files:
                    by_base.setdefault(base_key(f.name), {}).setdefault(f.name, []).append(f)
            # 1) convert everything into a temporary folder first: a failure never touches the mods folder
            staged: Dict[str, List[Tuple[str, Path]]] = {}
            for n, rel in enumerate(rels):
                try:
                    staged[rel] = self._convert_one(rel, by_base, Path(tmp) / str(n))
                except EngineError as exc:
                    self.log(f"{Path(rel).name}: {exc}", "error")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"Failed to convert {Path(rel).name}: {exc}", "error")
            done = [r for r in rels if staged.get(r)]
            if not done:
                self.log("Nothing was converted.", "warn")
                return results
            # 2) switch off the Android files that are on: the game gets its original files back
            on = [r for r in done if r in eng.cfg.enabled_mods]
            if on:
                eng.disable_many(on)
            # 3) put the PC files into their character folder
            units: "OrderedDict[tuple, List[str]]" = OrderedDict()
            unknown: set = set()
            for r in done:
                name = Path(r).name
                base = folder_name(self.names, name) or (describe(name).split(" · ")[-1] or Path(name).stem)
                hint_unknown(self.names, base, self.log, unknown)
                units.setdefault((Path(r).parent.as_posix(), base), []).append(r)
            replaceable = {eng.mods_dir / r for r in done}
            written = set()
            for (_, base), group in units.items():
                dest = pick_folder(eng.mods_dir, base, [g for r in group for g, _ in staged[r]], replaceable)
                if dest.name != base:
                    self.log(f"A different mod with the same file names is already in '{base}': using '{dest.name}'.", "warn")
                dest.mkdir(parents=True, exist_ok=True)
                for r in group:
                    for gname, tmp_file in staged[r]:
                        target = dest / gname
                        part = target.with_name(target.name + ".tmp")
                        shutil.copyfile(tmp_file, part)
                        os.replace(part, target)
                        written.add(target)
                        results.setdefault(r, []).append(target.relative_to(eng.mods_dir).as_posix())
                        self.log(f"  {dest.name}\\{gname} (PC format)", "ok")
            # 4) remove the Android originals (unless the PC file replaced one at the same place)
            for r in done:
                src = eng.mods_dir / r
                if src in written:
                    continue
                try:
                    src.unlink()
                    prune_empty(eng.mods_dir, src.parent)
                except OSError as exc:
                    self.log(f"Could not delete the Android file {src.name}: {exc}", "warn")
            n_out = sum(len(v) for v in results.values())
            self.log(f"Conversion finished: {len(done)} Android file(s) converted to {n_out} PC file(s); the Android originals were deleted.", "ok")
        return results

    def _convert_one(self, rel: str, by_base, out_dir: Path) -> List[Tuple[str, Path]]:
        """Build the PC bundles of one mod file into out_dir. Returns [(game file name, path)]."""
        eng = self.engine
        src = eng.mods_dir / rel
        if not src.is_file():
            raise EngineError("mod file not found")
        cands = by_base.get(base_key(src.name))
        if not cands:
            raise EngineError("no game files found for this character/bundle. Check the Game Executable path.")
        self.log(f"Converting {src.name} to PC format...", "info")
        out_dir.mkdir(parents=True, exist_ok=True)
        outs: List[Tuple[str, Path]] = []
        for gname, files in sorted(cands.items()):
            res = convert_bundle(src, self._original_source(files), self.log)
            if res is None:
                continue
            data, done = res
            f = out_dir / gname
            f.write_bytes(data)
            outs.append((gname, f))
            self.log(f"  {gname}: {', '.join(n for _, n in done)} -> PC format", "info")
        if not outs:
            raise EngineError("none of its assets exist in the current game bundles; nothing was converted.")
        return outs
