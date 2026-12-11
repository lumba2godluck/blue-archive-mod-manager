"""Readable character names for the mod list ("Hasumi (Track)" instead of "ch0190_home").

Source: https://github.com/Agent-0808/BA-characters-internal-id (data from Kivo Wiki, license CC BY-SA 4.0).
The table lives in character_names.json next to the app; "Update names" in Settings downloads a fresh copy.
Only the standard library is used.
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
        self.table: Dict[str, str] = {}
        self.updated = ""

    def load(self) -> int:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            names = raw.get("names", {})
            self.table = {str(k).lower(): str(v) for k, v in names.items()}
            self.updated = str(raw.get("_meta", {}).get("updated", ""))
        except FileNotFoundError:
            self.table = {}
        except (OSError, ValueError, AttributeError) as exc:
            self.log(f"Could not read {self.path.name} ({exc}). Names are off.", "warn")
            self.table = {}
        return len(self.table)

    def save(self) -> None:
        meta = {"source": SOURCE_URL, "license": "CC BY-SA 4.0", "credit": CREDIT, "updated": self.updated}
        self.path.write_text(json.dumps({"_meta": meta, "names": self.table}, indent=1, ensure_ascii=False, sort_keys=True),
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
        return f"{len(self.table)} names loaded{when}."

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
        self.table, self.updated = table, time.strftime("%Y-%m-%d")
        try:
            self.save()
        except OSError as exc:
            raise EngineError(f"Names loaded but could not be saved: {exc}")
        self.log(f"Character names updated: {len(table)} entries.", "ok")
        return len(table)
