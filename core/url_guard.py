"""Shared download-URL ingestion guard.

Blocks two classes of accidental/undesired targets before they reach a backend:

* schemes other than ``http``/``https``/``tg`` (e.g. ``file:``, ``ftp:``);
* loopback/private/link-local/reserved literal addresses and localhost names.

DNS names that *resolve* to private addresses and redirects to them are a known
residual (engines resolve later); this is a best-effort ingestion guard, not a
network sandbox. Set ``network.allow_private_hosts`` to permit LAN downloads.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlparse

ALLOWED_SCHEMES = ("http", "https", "tg")


@dataclass(frozen=True)
class UrlCheck:
    ok: bool
    reason: str = ""


def check_url(url: str, *, allow_private: bool = False) -> UrlCheck:
    """Validate a user-supplied download URL. Pure and synchronous (no DNS)."""
    try:
        parsed = urlparse(str(url).strip())
    except Exception:
        return UrlCheck(False, "malformed URL")

    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        shown = scheme or "none"
        return UrlCheck(False, f"unsupported scheme '{shown}' (allowed: http, https, tg)")

    host = (parsed.hostname or "").strip().lower().strip(".")
    if not host:
        return UrlCheck(False, "URL has no host")

    if host == "localhost" or host.endswith(".localhost") or host == "local" or host.endswith(".local"):
        if not allow_private:
            return UrlCheck(False, f"local host '{host}' blocked (enable network.allow_private_hosts to allow)")
        return UrlCheck(True)

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None

    if address is not None and not allow_private:
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_multicast or address.is_reserved or address.is_unspecified):
            return UrlCheck(False, f"private/reserved address {address} blocked (enable network.allow_private_hosts to allow)")

    return UrlCheck(True)
