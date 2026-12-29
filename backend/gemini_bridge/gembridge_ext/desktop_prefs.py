"""Single source of truth for desktop companion preferences (desktop_prefs.json, MIT)."""

from __future__ import annotations

import math
from pathlib import Path
import threading
from typing import Any

from ..settings import read_json, write_json

DESKTOP_PREFS_FILE = "desktop_prefs.json"

HUD_SPLIT_RATIOS = ("3:1", "3.5:1", "4:1")
HUD_PAGE_SIZES = (20, 50, 100)
DEFAULT_HUD_MAX_ITEMS = 20
DEFAULT_CHECKPOINT_MAX_COUNT = 100
DEFAULT_HUD_SPLIT_RATIO = "3:1"
DEFAULT_MENTION_PREFIX = "ArcPilot"

DEFAULT_ANIMATION_PREFS: dict[str, int] = {
    "enterMs": 320,
    "drawerMs": 320,
    "viewMs": 260,
    "morphMs": 420,
    "staggerMs": 70,
    "loadDelayMs": 150,
}

CONSOLE_SETTING_KEYS = (
    "theme",
    "hudMaxItems",
    "checkpointMaxCount",
    "hudMaxSplitRatio",
    "skipSessionTicket",
    "desktopNotify",
    "hudDockEnabled",
    "hudFollowMinimize",
    "autoMentionPillVisible",
    "autoMentionAllChats",
    "autoMentionPrefix",
    "taskDetailFileFilter",
    "taskDetailDiffMode",
    "animationPrefs",
)

DEFAULT_DESKTOP_PREFS: dict[str, Any] = {
    "mode": "tunnel",
    "authMode": "secret-url",
    "origin": "",
    "tunnelToken": "",
    "port": None,
    "desktopNotify": True,
    "hudDockEnabled": True,
    "hudFollowMinimize": True,
    "hudMaxItems": DEFAULT_HUD_MAX_ITEMS,
    "checkpointMaxCount": DEFAULT_CHECKPOINT_MAX_COUNT,
    "hudMaxSplitRatio": DEFAULT_HUD_SPLIT_RATIO,
    "skipSessionTicket": False,
    "theme": "light",
    "autoMentionPillVisible": True,
    "autoMentionAllChats": False,
    "autoMentionPrefix": DEFAULT_MENTION_PREFIX,
    "taskDetailFileFilter": {"prod": True, "test": True},
    "taskDetailDiffMode": "unified",
    "animationPrefs": dict(DEFAULT_ANIMATION_PREFS),
}

ALLOWED_KEYS = frozenset(DEFAULT_DESKTOP_PREFS)
_PREFS_LOCK = threading.RLock()


def normalize_hud_page_size(value: Any, *, default: int = DEFAULT_HUD_MAX_ITEMS) -> int:
    try:
        val = int(value)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    if val in HUD_PAGE_SIZES:
        return val
    if val <= 35:
        return 20
    if val <= 75:
        return 50
    return 100


def normalize_checkpoint_max_count(val: Any, default: int = DEFAULT_CHECKPOINT_MAX_COUNT) -> int:
    if isinstance(val, str) and val.strip().lower() == "unlimited":
        return 0
    if isinstance(val, bool) or not isinstance(val, (str, int)):
        return default
    try:
        count = int(val)
    except ValueError:
        return default
    if count < 0:
        return default
    if count == 0:
        return 0
    return 100 if count <= 300 else 500


def normalize_animation_prefs(raw: Any) -> dict[str, int]:
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, int] = {}
    for key, default in DEFAULT_ANIMATION_PREFS.items():
        val = src.get(key)
        if isinstance(val, bool) or val is None or val == "":
            out[key] = default
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            out[key] = default
            continue
        if not math.isfinite(num):
            out[key] = default
            continue
        out[key] = max(0, min(1000, int(round(num))))
    return out


def sanitize_desktop_prefs(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize desktop companion preferences."""
    src = raw if isinstance(raw, dict) else {}
    mode = src.get("mode") if src.get("mode") in ("tunnel", "serve") else "tunnel"
    auth_mode = src.get("authMode") if src.get("authMode") in ("oauth", "secret-url") else "oauth"
    origin = str(src.get("origin") or "").strip()
    tunnel_token = str(src.get("tunnelToken") or "").strip()
    port_raw = src.get("port")
    port = None
    if port_raw not in (None, ""):
        try:
            val = int(port_raw)
            if 1024 <= val <= 65535:
                port = val
        except (TypeError, ValueError):
            port = None
    hud_max_items = DEFAULT_HUD_MAX_ITEMS
    if "hudMaxItems" in src and src.get("hudMaxItems") not in (None, ""):
        hud_max_items = normalize_hud_page_size(src.get("hudMaxItems"), default=DEFAULT_HUD_MAX_ITEMS)
    ratio_raw = str(src.get("hudMaxSplitRatio") or "").strip()
    hud_max_split_ratio = ratio_raw if ratio_raw in HUD_SPLIT_RATIOS else DEFAULT_HUD_SPLIT_RATIO
    theme = src.get("theme")
    mention_prefix = (
        str(src.get("autoMentionPrefix") or "").strip().lstrip("@").strip()[:48] or DEFAULT_MENTION_PREFIX
    )
    raw_filter = src.get("taskDetailFileFilter")
    file_filter = (
        {"prod": bool(raw_filter.get("prod", True)), "test": bool(raw_filter.get("test", True))}
        if isinstance(raw_filter, dict)
        else {"prod": True, "test": True}
    )
    diff_mode = "split" if src.get("taskDetailDiffMode") == "split" else "unified"
    return {
        "mode": mode,
        "authMode": auth_mode,
        "origin": origin,
        "tunnelToken": tunnel_token,
        "port": port,
        "desktopNotify": bool(src.get("desktopNotify", True)),
        "hudDockEnabled": bool(src.get("hudDockEnabled", True)),
        "hudFollowMinimize": bool(src.get("hudFollowMinimize", True)),
        "hudMaxItems": hud_max_items,
        "checkpointMaxCount": normalize_checkpoint_max_count(src.get("checkpointMaxCount")),
        "hudMaxSplitRatio": hud_max_split_ratio,
        "skipSessionTicket": bool(src.get("skipSessionTicket", False)),
        "theme": theme if theme in ("light", "sage", "dark") else DEFAULT_DESKTOP_PREFS["theme"],
        "autoMentionPillVisible": bool(src.get("autoMentionPillVisible", True)),
        "autoMentionAllChats": bool(src.get("autoMentionAllChats", False)),
        "autoMentionPrefix": mention_prefix,
        "taskDetailFileFilter": file_filter,
        "taskDetailDiffMode": diff_mode,
        "animationPrefs": normalize_animation_prefs(src.get("animationPrefs")),
    }


def load_desktop_prefs(directory: Path) -> dict[str, Any]:
    with _PREFS_LOCK:
        raw = read_json(Path(directory) / DESKTOP_PREFS_FILE, {})
        return sanitize_desktop_prefs(raw)


def save_desktop_prefs(directory: Path, prefs: dict[str, Any]) -> dict[str, Any]:
    target_dir = Path(directory)
    with _PREFS_LOCK:
        target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cleaned = sanitize_desktop_prefs(prefs)
        write_json(target_dir / DESKTOP_PREFS_FILE, cleaned)
        return cleaned


def update_desktop_pref(directory: Path, key: str, value: Any) -> dict[str, Any]:
    with _PREFS_LOCK:
        prefs = load_desktop_prefs(directory)
        prefs[key] = value
        return save_desktop_prefs(directory, prefs)


def update_desktop_prefs(
    directory: Path,
    updates: dict[str, Any] | None,
    *,
    allowed_keys: tuple[str, ...] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Atomically read-modify-write desktop_prefs.json from live disk state."""
    src = updates if isinstance(updates, dict) else {}
    with _PREFS_LOCK:
        prefs = load_desktop_prefs(directory)
        keys = allowed_keys if allowed_keys is not None else ALLOWED_KEYS
        for key in keys:
            if key in src:
                if key == "animationPrefs" and isinstance(src[key], dict) and isinstance(prefs.get(key), dict):
                    prefs[key] = {**prefs[key], **src[key]}
                else:
                    prefs[key] = src[key]
        return save_desktop_prefs(directory, prefs)


def get_checkpoint_max_count(directory: Path) -> int:
    return int(load_desktop_prefs(directory)["checkpointMaxCount"])


def load_hud_max_items(directory: Path) -> int:
    """Return configured card page size for Sidecar HUD (20 / 50 / 100, default 20)."""
    return int(load_desktop_prefs(directory).get("hudMaxItems", DEFAULT_HUD_MAX_ITEMS))
