"""Failover selection invariants (single source for the dispatcher path)."""

from types import SimpleNamespace

from core.failover import choose_failover


def _backend(name, *, willing=True, raises=False):
    def can_handle(url):
        if raises:
            raise RuntimeError("probe failed")
        return willing
    return SimpleNamespace(name=name, can_handle=can_handle)


def test_chain_prefers_cyberdrop_then_anypic_for_gallery():
    backends = {
        "cyberdrop-dl": _backend("cyberdrop-dl"),
        "anypic-dl": _backend("anypic-dl"),
    }
    chosen = choose_failover("gallery-dl", "https://example.com/a", backends, {})
    assert chosen is backends["cyberdrop-dl"]


def test_disabled_and_unwilling_candidates_are_skipped():
    backends = {
        "cyberdrop-dl": _backend("cyberdrop-dl"),
        "anypic-dl": _backend("anypic-dl"),
    }
    chosen = choose_failover(
        "gallery-dl", "https://example.com/a", backends,
        {"enable_failover_to_cyberdrop": False},
    )
    assert chosen is backends["anypic-dl"]

    backends["cyberdrop-dl"] = _backend("cyberdrop-dl", willing=False)
    chosen = choose_failover("gallery-dl", "https://example.com/a", backends, {})
    assert chosen is backends["anypic-dl"]

    backends["cyberdrop-dl"] = _backend("cyberdrop-dl", raises=True)
    chosen = choose_failover("gallery-dl", "https://example.com/a", backends, {})
    assert chosen is backends["anypic-dl"]


def test_gallery_chain_prefers_cyberdrop_then_ytdlp_then_anypic():
    backends = {name: _backend(name) for name in ("cyberdrop-dl", "yt-dlp", "anypic-dl")}
    url = "https://example.com/a"

    assert choose_failover("gallery-dl", url, backends, {}) is backends["cyberdrop-dl"]
    assert choose_failover(
        "gallery-dl", url, backends, {"enable_failover_to_cyberdrop": False}
    ) is backends["yt-dlp"]
    assert choose_failover(
        "gallery-dl", url, backends,
        {"enable_failover_to_cyberdrop": False, "enable_failover_to_ytdlp": False},
    ) is backends["anypic-dl"]


def test_no_chain_when_already_failed_over_or_unknown_engine():
    backends = {"anypic-dl": _backend("anypic-dl")}
    assert choose_failover(
        "yt-dlp", "https://example.com/a", backends, {}, already_failed_over=True
    ) is None
    assert choose_failover("unknown-engine", "https://example.com/a", backends, {}) is None


def test_unregistered_candidate_is_skipped():
    assert choose_failover("yt-dlp", "https://example.com/a", {}, {}) is None


def test_cyberdrop_chain_falls_back_to_ytdlp_for_drive():
    backends = {"yt-dlp": _backend("yt-dlp")}
    chosen = choose_failover(
        "cyberdrop-dl", "https://drive.google.com/drive/folders/abc", backends, {})
    assert chosen is backends["yt-dlp"]


def test_cyberdrop_chain_falls_back_to_ytdlp_for_yandex_disk():
    backends = {"yt-dlp": _backend("yt-dlp")}
    chosen = choose_failover(
        "cyberdrop-dl", "https://disk.yandex.com/d/abc", backends, {})
    assert chosen is backends["yt-dlp"]
