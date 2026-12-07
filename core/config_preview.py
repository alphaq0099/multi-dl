"""Read a config file for a safe, masked read-only preview."""

from __future__ import annotations

import json
import re
from pathlib import Path
MAX_PREVIEW_CHARS = 4000

_SECRET_WORDS = ("cookie", "token", "password", "secret", "api_hash",
                 "authorization", "credential")

_CONF_SECRET_FLAGS = (
    "username", "password", "video-password", "ap-password", "authorization",
)


def _is_secret_key(key: str) -> bool:
    lowered = str(key).lower()
    return any(word in lowered for word in _SECRET_WORDS)


def _mask_value(value, key: str = ""):
    if isinstance(value, dict):
        return {k: _mask_value(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_value(item, key) for item in value]
    if key and _is_secret_key(key) and value not in (None, ""):
        return "••••••"
    return value


def _mask_conf(text: str) -> str:
    pattern = re.compile(
        r"(?im)^(\s*--(?:" + "|".join(_CONF_SECRET_FLAGS) + r")\s+)(\S.*)$")
    return pattern.sub(r"\1••••••", text)


def mask_config_text(path: Path, limit: int = MAX_PREVIEW_CHARS) -> str:
    """Return config text with obvious credentials masked and size capped."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "File not found."
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = None
        if data is not None:
            text = json.dumps(_mask_value(data), indent=2, ensure_ascii=False)
    else:
        text = _mask_conf(text)
    if len(text) > limit:
        text = text[:limit].rstrip() + "\n… (truncated)"
    return text
