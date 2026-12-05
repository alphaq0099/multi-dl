"""Unwrap media-redirect pages to the actual media URL.

Some sites serve an interstitial page whose only purpose is to redirect to the
real media file, with the target passed in a query parameter. Downloader
extractors do not understand these pages (they fail with "no media found"), so
ingestion unwraps the known ones and stores the real target instead.
"""

from __future__ import annotations

from urllib.parse import urlparse, parse_qsl

# (host, path) endpoints that serve a redirect page with the media URL in a
# query parameter. Extend conservatively: only endpoints that never host media
# themselves belong here.
_REDIRECT_ENDPOINTS = {
    ("reddit.com", "/media"),
}

# Query parameter names that may carry the target media URL.
_URL_PARAMS = ("url", "u", "media", "img", "image", "link", "target", "file")


def unwrap_media_url(url: str) -> str:
    """Return the embedded media URL for known redirect pages, else *url*."""
    try:
        parsed = urlparse(str(url).strip())
    except Exception:
        return url
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").rstrip("/") or "/"
    if (host, path) not in _REDIRECT_ENDPOINTS:
        return url
    try:
        params = parse_qsl(parsed.query, keep_blank_values=True)
    except Exception:
        return url
    for key, value in params:
        if key.lower() not in _URL_PARAMS:
            continue
        candidate = value.strip()
        try:
            inner = urlparse(candidate)
        except Exception:
            continue
        if inner.scheme in ("http", "https") and inner.netloc:
            return candidate
    return url
