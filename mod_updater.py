"""Update old single-file mods to the current (split) game bundles. Requires UnityPy."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List

from mod_engine import EngineError, ModEngine, base_key, describe, match_key
from mod_organizer import folder_name, hint_unknown, names_ready, pick_folder

SUPPORTED = ("Texture2D", "TextAsset")  # asset types that are copied from the old mod


class ModUpdater:
    def __init__(self, engine: ModEngine, log, names=None):
        self.engine = engine
        self.log = log
        self.names = names  # CharacterNames: readable folder names ("Hasumi (Track)")

    # ---------- UnityPy helpers ----------
    @staticmethod
    def _load(path: Path):
        try:
            import UnityPy
        except ImportError:
            raise EngineError("UnityPy is not installed. Run: pip install UnityPy")
        return UnityPy.load(str(path))

    def _assets(self, env) -> Dict[tuple, object]:
        """(type, name) -> object for the supported asset types in a loaded bundle."""
        out = {}
        for obj in env.objects:
            tname = obj.type.name
            if tname not in SUPPORTED:
                continue
            try:
                data = obj.read()
                name = getattr(data, "m_Name", None) or getattr(data, "name", None)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Could not read a {tname}: {exc}", "warn")
                continue
            if name:
                out[(tname, name)] = obj
        return out

    @staticmethod
    def _replace(game_obj, mod_obj, tname: str) -> None:
        g, m = game_obj.read(), mod_obj.read()
        if tname == "TextAsset":
            g.m_Script = m.m_Script
            g.save()
            return
        img = m.image  # Texture2D
        try:
            setter = getattr(g, "set_image", None)
            if setter:
                setter(img)
            else:
                g.image = img
            g.save()
        except Exception:  # noqa: BLE001  (e.g. no encoder for the compressed format): fall back to RGBA32
            from UnityPy.enums import TextureFormat
            g.m_TextureFormat = TextureFormat.RGBA32
            setter = getattr(g, "set_image", None)
            if setter:
                setter(img)
            else:
                g.image = img
            g.save()

    @staticmethod
    def _save(env) -> bytes:
        try:
            return env.file.save(packer="original")
        except Exception:  # noqa: BLE001
            return env.file.save(packer="lz4")

    def _original_source(self, files: List[Path]) -> Path:
        """Prefer the backed-up original (the game file may currently contain another mod)."""
        for f in files:
            b = self.engine._backup_path(f)
            if b.exists():
                return b
        return files[0]

    # ---------- main ----------
    def update_files(self, paths: List[Path]) -> List[str]:
        """Convert old mods. Returns the new mod files as paths relative to mods_dir."""
        eng = self.engine
        names_ready(self.names, self.log)
        with eng.lock:
            idx = eng._get_index(force=True)
            by_base: Dict[str, Dict[str, List[Path]]] = {}
            for files in idx.values():
                for f in files:
                    by_base.setdefault(base_key(f.name), {}).setdefault(f.name, []).append(f)
            outputs: List[str] = []
            for old in paths:
                try:
                    outputs += self._update_one(Path(old), idx, by_base)
                except EngineError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self.log(f"Failed to update {Path(old).name}: {exc}", "error")
            self.log(f"Update finished: {len(outputs)} new mod file(s) created in the character folders of {eng.mods_dir}.",
                     "ok" if outputs else "warn")
            return outputs

    def _update_one(self, old: Path, idx, by_base) -> List[str]:
        eng = self.engine
        if match_key(old.name) in idx:
            self.log(f"{old.name}: already matches a current game file, no update needed.", "info")
            return []
        cands = by_base.get(base_key(old.name))
        if not cands:
            self.log(f"{old.name}: no game files found for this character/bundle. Check the name and game path.", "warn")
            return []
        mod_assets = self._assets(self._load(old))
        if not mod_assets:
            self.log(f"{old.name}: no supported assets (Texture2D / TextAsset) found inside.", "warn")
            return []
        self.log(f"Updating {old.name}: {len(mod_assets)} assets -> {len(cands)} current game bundle(s)...", "info")
        ident = folder_name(self.names, old.name) or describe(old.name).split(" · ")[-1] or old.stem
        hint_unknown(self.names, ident, self.log, set())
        used, failed, built = set(), set(), []  # built: (game file name, bytes)
        for gname, files in sorted(cands.items()):
            env = self._load(self._original_source(files))
            game_assets = self._assets(env)
            hits = [k for k in game_assets if k in mod_assets]
            if not hits:
                continue
            ok = 0
            for k in hits:
                try:
                    self._replace(game_assets[k], mod_assets[k], k[0])
                    ok += 1
                    used.add(k)
                except Exception as exc:  # noqa: BLE001
                    failed.add(k)
                    self.log(f"  {gname}: failed to replace {k[0]} '{k[1]}': {exc}", "error")
            if not ok:
                continue
            built.append((gname, self._save(env)))
            self.log(f"  {gname}: replaced {ok} asset(s)", "ok")
        if failed:
            self.log(f"  {len(failed)} asset(s) FAILED to replace (see the errors above): "
                     + ", ".join(n for _, n in sorted(failed)[:8]), "error")
        missing = [k for k in mod_assets if k not in used and k not in failed]
        if missing:
            self.log(f"  {len(missing)} asset(s) were not found in any current bundle and were skipped: "
                     + ", ".join(n for _, n in missing[:8]) + (" ..." if len(missing) > 8 else ""), "warn")
        if not built:
            self.log(f"{old.name}: none of its assets exist in the current game bundles; nothing was created.", "warn")
            return []
        # all files of this mod go into the character's folder (created if it does not exist yet)
        out_dir = pick_folder(eng.mods_dir, ident, [g for g, _ in built])
        if out_dir.name != ident:
            self.log(f"A different mod with the same file names is already in '{ident}': using '{out_dir.name}'.", "warn")
        out_dir.mkdir(parents=True, exist_ok=True)
        outs = []
        for gname, data in built:
            target = out_dir / gname
            part = target.with_name(target.name + ".tmp")
            part.write_bytes(data)
            os.replace(part, target)
            outs.append(target.relative_to(eng.mods_dir).as_posix())
        return outs
