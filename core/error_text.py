"""Turn engine/tool wrapper errors into the actual failure reason."""

from __future__ import annotations

import re

_WRAPPERS = (
    re.compile(r"^[a-z0-9_.-]+-dlp? download failed with fallback [^:]*cookies:\s*", re.I),
    re.compile(r"^[a-z0-9_.-]+-dlp? (?:download )?failed:\s*", re.I),
    re.compile(r"^(?:download|fetch|request) (?:failed|error)[^:]*:\s*", re.I),
    re.compile(r"^DownloadFailedError:\s*", re.I),
    re.compile(r"^error:\s*", re.I),
)


def error_reason(message: str) -> str:
    """Return the most useful part of a download error.

    Engines wrap the real cause in prefixes such as
    ``yt-dlp download failed with fallback firefox cookies: ERROR: ...``.
    This strips those wrappers, keeps the last line of multi-line output, and
    removes a leading ``ERROR:`` marker. The original text is never destroyed;
    callers can still show it separately.
    """
    raw = str(message or "").strip()
    if not raw:
        return "Unknown error"

    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    text = lines[-1] if len(lines) > 1 else " ".join(raw.split())

    changed = True
    while changed:
        changed = False
        for pattern in _WRAPPERS:
            stripped = pattern.sub("", text, count=1)
            if stripped != text:
                text = stripped.strip()
                changed = True
                break

    marker = text.upper().rfind("ERROR:")
    if marker != -1:
        tail = text[marker + len("ERROR:"):].strip()
        if tail:
            text = tail

    text = re.sub(r"^(?:error|exception):\s*", "", text, flags=re.I).strip()
    return text or raw
