"""Pure engine-failover selection.

The dispatcher used to inline its chain, enable flags, and ``can_handle`` checks
inside the download path. This module is the single authority for choosing a
fallback; callers only perform the actual retry.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

FAILOVER_CHAIN = {
    "gallery-dl": ("cyberdrop-dl", "yt-dlp", "anypic-dl"),
    "cyberdrop-dl": ("gallery-dl", "anypic-dl", "yt-dlp"),
    "yt-dlp": ("anypic-dl",),
    "anypic-dl": ("yt-dlp",),
}

FAILOVER_SETTINGS = {
    "cyberdrop-dl": "enable_failover_to_cyberdrop",
    "gallery-dl": "enable_failover_to_gallerydl",
    "anypic-dl": "enable_failover_to_anypic",
    "yt-dlp": "enable_failover_to_ytdlp",
}


def choose_failover(
    failing_engine: str,
    url: str,
    backends: Mapping[str, Any],
    backend_config: Mapping[str, Any],
    *,
    already_failed_over: bool = False,
) -> Optional[Any]:
    """Return the first eligible fallback backend, or ``None``.

    A candidate must be registered, enabled for the failing engine, and claim the
    URL via ``can_handle``. Exceptions from third-party ``can_handle`` are treated
    as "not willing" rather than aborting the download.
    """
    if already_failed_over:
        return None
    for alternate in FAILOVER_CHAIN.get(failing_engine, ()):
        setting = FAILOVER_SETTINGS.get(alternate)
        if setting and not backend_config.get(setting, True):
            continue
        candidate = backends.get(alternate)
        if candidate is None:
            continue
        try:
            if not candidate.can_handle(url):
                continue
        except Exception:
            continue
        return candidate
    return None
