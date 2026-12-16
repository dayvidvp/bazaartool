"""Configuration paths, settings persistence, and game directory detection."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ICONS_DIR = DATA_DIR / "icons"
STATIC_DIR = BASE_DIR / "static"
LOGS_DIR = Path(os.environ.get("BAZAAR_LOGS_DIR", str(BASE_DIR / "logs")))
HEALTH_LOG = LOGS_DIR / "health.log"

BAZAAR_DIR = Path(
    os.environ.get(
        "BAZAAR_DIR",
        str(Path.home() / "AppData" / "LocalLow" / "Tempo Storm" / "The Bazaar"),
    )
)
GAME_DATA_DB = Path(
    os.environ.get(
        "BAZAAR_DB_PATH",
        str(BAZAAR_DIR / "prod" / "cache" / "GameData.db"),
    )
)
PLAYER_LOG = Path(os.environ.get("BAZAAR_PLAYER_LOG", str(BAZAAR_DIR / "Player.log")))
PLAYER_PREV_LOG = Path(
    os.environ.get("BAZAAR_PLAYER_PREV_LOG", str(BAZAAR_DIR / "Player-prev.log"))
)

META_BUILDS_CACHE = DATA_DIR / "meta_builds_cache.json"
META_STATS_FILE = Path(os.environ.get("BAZAAR_META_STATS", str(DATA_DIR / "meta_stats.json")))
LAST_CAPTURE_PNG = DATA_DIR / "last_capture.png"
SETTINGS_FILE = DATA_DIR / "settings.json"

HOST = os.environ.get("BAZAAR_HELPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("BAZAAR_HELPER_PORT", "8765"))
BUILDS_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
MAX_BOARD_SLOTS = 10

DATA_DIR.mkdir(parents=True, exist_ok=True)
ICONS_DIR.mkdir(parents=True, exist_ok=True)

_RE_MONO_PATH = re.compile(r"Mono path\[0\] = '([^']+)/TheBazaar_Data/Managed'")


def detect_bazaar_data_dir() -> Path | None:
    """Locate TheBazaar_Data directory from env, logs, or common Steam paths."""
    env_dir = os.environ.get("BAZAAR_GAME_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        if (p / "TheBazaar_Data").is_dir():
            return p / "TheBazaar_Data"
        if p.name == "TheBazaar_Data" and p.is_dir():
            return p

    for log_file in (PLAYER_LOG, PLAYER_PREV_LOG):
        if log_file.exists():
            try:
                with log_file.open("r", encoding="utf-8", errors="ignore") as f:
                    for _ in range(40):
                        line = f.readline()
                        if not line:
                            break
                        m = _RE_MONO_PATH.search(line)
                        if m:
                            candidate = Path(m.group(1)) / "TheBazaar_Data"
                            if candidate.is_dir():
                                return candidate
            except Exception:
                pass

    common_roots = [
        Path(r"C:\Program Files (x86)\Steam\steamapps\common\The Bazaar\TheBazaar_Data"),
        Path(r"C:\SteamLibrary\steamapps\common\The Bazaar\TheBazaar_Data"),
        Path(r"D:\SteamLibrary\steamapps\common\The Bazaar\TheBazaar_Data"),
        Path(r"E:\SteamLibrary\steamapps\common\The Bazaar\TheBazaar_Data"),
        Path(r"F:\SteamLibrary\steamapps\common\The Bazaar\TheBazaar_Data"),
    ]
    for c in common_roots:
        if c.is_dir():
            return c
    return None


BAZAAR_DATA_DIR = detect_bazaar_data_dir()


SUPPORTED_LANGUAGES = ("nl", "en")
DEFAULT_LANGUAGE = "nl"


def normalize_language(lang: Any) -> str:
    value = str(lang or "").strip().lower()
    return value if value in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def load_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "capture_target": "primary",
        "auto_scan_choices": True,
        "mono_capture_enabled": True,
        "language": DEFAULT_LANGUAGE,
        "overlay_geometry": {"x": 24, "y": 24, "width": 410, "height": 740},
        "overlay_collapsed": False,
        "overlay_autosize": True,
        "markers_enabled": True,
        "hide_combat_result": True,
    }
    if not SETTINGS_FILE.exists():
        return defaults
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            target = str(data.get("capture_target") or "primary")
            if target == "auto":
                target = "primary"
            language = normalize_language(data.get("language"))
            return {**defaults, **data, "capture_target": target, "language": language}
    except Exception:
        pass
    return defaults


def save_settings(settings: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def board_offset(max_slots: int | None) -> int:
    """Eerste absolute socket (10-raster) van het bord: het spel centreert 4/6/8/10 slots.

    Optimizer-slots zijn relatief (0..max-1); absoluut = board_offset + relatief (HOME-226).
    """
    n = max(1, min(MAX_BOARD_SLOTS, int(max_slots or MAX_BOARD_SLOTS)))
    return (MAX_BOARD_SLOTS - n) // 2
