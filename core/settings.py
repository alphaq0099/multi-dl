"""Canonical engine names, concurrency limits, and credential environment keys.

One source of truth for values that were previously copied across
``core/config.py``, ``core/queue_manager.py``, and ``multi-dl.py``. Keep this
module dependency-free so every layer can import it without cycles.
"""

from __future__ import annotations

import os
from typing import Dict, Optional

# Default per-engine concurrency caps. Values intentionally match the historical
# defaults; changing a limit here changes both scheduling and validation.
ENGINE_LIMITS: Dict[str, int] = {
    "telegram-dl": 1,  # Prevent SQLite session file lock collisions
    "yt-dlp": 2,       # Cap concurrent FFmpeg muxing jobs
    "gallery-dl": 4,
    "terabox-dl": 2,
    "cyberdrop-dl": 2,
    "anypic-dl": 2,
}

# Accept both spellings used across config files, CLI flags, and router names.
ENGINE_ALIASES: Dict[str, str] = {
    "yt_dlp": "yt-dlp",
    "gallery_dl": "gallery-dl",
    "telegram_dl": "telegram-dl",
    "terabox_dl": "terabox-dl",
    "cyberdrop_dl": "cyberdrop-dl",
    "anypic_dl": "anypic-dl",
}

# Canonical config path -> primary environment variable.
ENV_CREDENTIAL_MAP: Dict[str, str] = {
    "telegram_dl.api_id": "TELEGRAM_API_ID",
    "telegram_dl.api_hash": "TELEGRAM_API_HASH",
    "terabox_dl.ndus_cookie": "TERABOX_NDUS_COOKIE",
    "terabox_dl.js_token": "TERABOX_JS_TOKEN",
    "network.proxy": "GLOBAL_PROXY",
}

# Legacy environment variables still accepted for a canonical path.
ENV_CREDENTIAL_ALIASES: Dict[str, tuple[str, ...]] = {
    "terabox_dl.ndus_cookie": ("TERABOX_NDUS",),
}


def canonical_engine(name: Optional[str]) -> str:
    """Normalize a backend identifier to its hyphenated canonical form."""
    if not name:
        return ""
    clean = name.strip()
    return ENGINE_ALIASES.get(clean, clean)


def env_value_for(path: str) -> Optional[str]:
    """Return the first configured environment value for a canonical config path."""
    names = (ENV_CREDENTIAL_MAP.get(path),) + ENV_CREDENTIAL_ALIASES.get(path, ())
    for name in names:
        if not name:
            continue
        value = os.getenv(name)
        if value:
            return value
    return None


def env_is_set(path: str) -> bool:
    """True when any primary or legacy environment variable supplies this path."""
    return env_value_for(path) is not None
