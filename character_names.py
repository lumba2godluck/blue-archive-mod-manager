"""Readable character names for the mod list ("Hasumi (Track)" instead of "ch0190_home").

Source: https://github.com/Agent-0808/BA-characters-internal-id (data from Kivo Wiki, license CC BY-SA 4.0).
The table lives in character_names.json next to the app; "Update names" in Settings downloads a fresh copy.
Names you add yourself (Settings > Character Names > Add name) are kept in character_names_custom.json: they win over
the downloaded table and are never lost by "Update names". Only the standard library is used.
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Optional

from config_manager import app_dir
from mod_engine import EngineError
from system_utils import resource_path

SOURCE_URL = "https://agent-0808.github.io/BA-characters-internal-id/data/students_data.csv"
CREDIT = ("Names: Kivo Wiki (kivo.wiki) via Agent-0808/BA-characters-internal-id, license CC BY-SA 4.0 "
          "(https://creativecommons.org/licenses/by-sa/4.0/).")
NAMES_PATH = app_dir() / "character_names.json"
_CODE_RE = re.compile(r"(?:ch|np)\d{4}")


def build_table(csv_text: str) -> Dict[str, str]:
    """students_data.csv -> {file id in lower case: 'Given name (Skin)'}. The first row of an id wins."""
    table: Dict[str, str] = {}
    for row in csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"))):
        key = (row.get("file_id") or "").strip().lower()
        given = (row.get("given_en") or row.get("given_jp") or row.get("given_cn") or row.get("full_en") or "").strip()
        if not key or not given or key in table:
            continue
        skin = (row.get("skin_en") or "").strip()
        table[key] = f"{given} ({skin})" if skin else given
    return table


class CharacterNames:
    def __init__(self, path: Path = NAMES_PATH, log: Optional[Callable[[str, str], None]] = None):
        self.path = Path(path)
        self.log = log or (lambda msg, level="info": None)
        self.base: Dict[str, str] = {}    # downloaded / bundled table
        self.custom: Dict[str, str] = {}  # the user's own names (win over the table)
        self._merged: Dict[str, str] = {}
        self.updated = ""

    @property
    def custom_path(self) -> Path:
        return self.path.with_name("character_names_custom.json")

    @property
    def table(self) -> Dict[str, str]:
        """The names in use: downloaded table + the user's own names."""
        return self._merged

    @table.setter
    def table(self, value: Dict[str, str]) -> None:
        self.base = dict(value)
        self._rebuild()

    def _rebuild(self) -> None:
        self._merged = {**self.base, **self.custom}

    def load(self) -> int:
        """Reads character_names.json next to the app; if it is not there, the copy bundled inside the .exe."""
        try:
            try:
                text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                text = resource_path(self.path.name).read_text(encoding="utf-8")  # bundled copy (see the .spec)
            raw = json.loads(text)
            names = raw.get("names", {})
            self.base = {str(k).lower(): str(v) for k, v in names.items()}
            self.updated = str(raw.get("_meta", {}).get("updated", ""))
        except FileNotFoundError:
            self.base = {}
        except (OSError, ValueError, AttributeError) as exc:
            self.log(f"Could not read {self.path.name} ({exc}). Names are off.", "warn")
            self.base = {}
        self._load_custom()
        self._rebuild()
        return len(self._merged)

    def _load_custom(self) -> None:
        try:
            raw = json.loads(self.custom_path.read_text(encoding="utf-8"))
            self.custom = {str(k).lower(): str(v) for k, v in raw.get("names", {}).items() if str(v).strip()}
        except FileNotFoundError:
            self.custom = {}
        except (OSError, ValueError, AttributeError) as exc:
            self.log(f"Could not read {self.custom_path.name} ({exc}). Your own names are off.", "warn")
            self.custom = {}

    def add_custom(self, code: str, name: str) -> str:
        """Add or change a name of your own, e.g. ('ch0400', 'Kokona (Swimsuit)'). Returns the normalised code."""
        m = _CODE_RE.search(code.strip().lower())
        key = m.group(0) if m else re.sub(r"[^a-z0-9_]", "", code.strip().lower())
        name = name.strip()
        if not key or not name:
            raise EngineError("Enter a code (for example ch0400) and a name.")
        self.custom[key] = name
        try:
            self.custom_path.write_text(json.dumps({"names": self.custom}, indent=1, ensure_ascii=False, sort_keys=True),
                                        encoding="utf-8")
        except OSError as exc:
            raise EngineError(f"Could not save {self.custom_path.name}: {exc}")
        self._rebuild()
        return key

    def save(self) -> None:
        meta = {"source": SOURCE_URL, "license": "CC BY-SA 4.0", "credit": CREDIT, "updated": self.updated}
        self.path.write_text(json.dumps({"_meta": meta, "names": self.base}, indent=1, ensure_ascii=False, sort_keys=True),
                             encoding="utf-8")

    def lookup(self, spine_name: str) -> Optional[str]:
        """'ch0165_spr_HD' -> tries 'ch0165_spr_hd', 'ch0165_spr', 'ch0165'; then the first chNNNN / npNNNN code."""
        key = spine_name.strip().lower()
        while key:
            if key in self.table:
                return self.table[key]
            if "_" not in key:
                break
            key = key.rsplit("_", 1)[0]
        m = _CODE_RE.search(spine_name.lower())
        return self.table.get(m.group(0)) if m else None

    def decorate(self, label: str) -> str:
        """'spinecharacters · ch0190_home' -> 'Hasumi (Track) · ch0190_home'; unknown ids stay as they are."""
        if not label or not self.table:
            return label
        spine = label.split(" · ")[-1]
        nice = self.lookup(spine)
        return f"{nice} · {spine}" if nice else label

    def status(self) -> str:
        if not self.table:
            return "No names loaded yet. Click Update names (needs internet)."
        when = f", updated {self.updated}" if self.updated else ""
        own = f", {len(self.custom)} of your own" if self.custom else ""
        return f"{len(self.table)} names loaded{when}{own}."

    def update(self) -> int:
        """Download a fresh table (background thread). Returns the number of names."""
        self.log("Downloading character names...", "info")
        try:
            req = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "SoraModStudio"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read().decode("utf-8-sig", "replace")
        except (urllib.error.URLError, OSError) as exc:
            raise EngineError(f"Could not download the character names: {exc}")
        table = build_table(text)
        if len(table) < 50:
            raise EngineError("The downloaded character list looks wrong; keeping the old names.")
        self.table, self.updated = table, time.strftime("%Y-%m-%d")  # your own names are added on top again
        try:
            self.save()
        except OSError as exc:
            raise EngineError(f"Names loaded but could not be saved: {exc}")
        self.log(f"Character names updated: {len(table)} entries.", "ok")
        return len(table)
