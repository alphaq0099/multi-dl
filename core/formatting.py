"""Shared byte formatting used by the terminal TUI and the desktop GUI."""

from __future__ import annotations

from typing import Optional


def format_bytes(size: Optional[float]) -> str:
    """Formats bytes into a human-readable string (B … PB). Unknown/negative → ``??``."""
    if size is None or size < 0:
        return "??"
    s = float(size)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if s < 1024.0:
            return f"{s:.2f} {unit}"
        s /= 1024.0
    return f"{s:.2f} PB"
