"""Configuration storage and loading (config.json)."""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable, Optional


def app_dir() -> Path:
    """Application folder (works both as a script and as a PyInstaller .exe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


CONFIG_PATH = app_dir() / "config.json"


@dataclass
class Config:
    game_exe: str = ""
    mods_dir: str = str(app_dir() / "mods")
    backups_dir: str = str(app_dir() / "backups")
    mod_ext: str = ".bundle"
    minimize_to_tray: bool = True
    include_beta: bool = False
    steam_app_id: str = "3557620"  # launch through Steam; empty = start the .exe directly
    crc_fix: bool = True  # auto-fix CRC of mod bundles so the game accepts them
    skeleton_viewer_jar: str = ""  # Spine Skeleton Viewer used by Preview
    enabled_mods: list = field(default_factory=list)  # posix paths relative to mods_dir


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH, log: Optional[Callable[[str, str], None]] = None):
        self.path = Path(path)
        self.log = log or (lambda msg, level="info": None)
        self.cfg = Config()

    def load(self) -> Config:
        cfg = Config()
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                known = {f.name: f for f in fields(Config)}
                for key, value in raw.items():
                    if key not in known:
                        continue
                    default = getattr(cfg, key)
                    if isinstance(default, bool) and isinstance(value, bool):
                        setattr(cfg, key, value)
                    elif isinstance(default, str) and isinstance(value, str):
                        setattr(cfg, key, value)
                    elif isinstance(default, list) and isinstance(value, list):
                        setattr(cfg, key, [str(v).replace("\\", "/") for v in value])
                self.log(f"Configuration loaded: {self.path}", "info")
            else:
                self.log("config.json not found, using default settings.", "info")
        except (OSError, json.JSONDecodeError) as exc:
            self.log(f"Failed to read config.json ({exc}). Using defaults.", "error")
        self.cfg = cfg
        for d in (cfg.mods_dir, cfg.backups_dir):
            try:
                Path(d).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self.log(f"Could not create folder {d}: {exc}", "error")
        return cfg

    def save(self) -> bool:
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(asdict(self.cfg), indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError as exc:
            self.log(f"Failed to save config.json: {exc}", "error")
            return False
