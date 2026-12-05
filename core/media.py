"""Shared filename → MediaType classification.

Cyberdrop-dl and TeraBox previously carried two divergent extension tables.
This is the union: every extension either engine recognized stays recognized.
"""

from __future__ import annotations

from pathlib import Path

from core.models import MediaType

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tiff"})
_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v"})
_AUDIO_EXTS = frozenset({".mp3", ".m4a", ".flac", ".ogg", ".wav", ".aac", ".opus"})
_DOCUMENT_EXTS = frozenset({
    ".zip", ".rar", ".7z", ".tar", ".gz", ".pdf", ".txt", ".cbz", ".cbr", ".epub",
})


def detect_media_type(filename: str) -> MediaType:
    """Infers the MediaType enum from a filename extension (UNKNOWN when unrecognized)."""
    ext = Path(filename).suffix.lower()
    if ext in _IMAGE_EXTS:
        return MediaType.IMAGE
    if ext in _VIDEO_EXTS:
        return MediaType.VIDEO
    if ext in _AUDIO_EXTS:
        return MediaType.AUDIO
    if ext in _DOCUMENT_EXTS:
        return MediaType.DOCUMENT
    return MediaType.UNKNOWN
