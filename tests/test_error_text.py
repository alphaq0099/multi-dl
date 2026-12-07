"""Tests for extracting the real failure reason from engine error wrappers."""

from core.error_text import error_reason


def test_strips_ytdlp_wrapper_leaving_python_cause():
    message = "yt-dlp download failed: expected string or bytes-like object, got 'bool'"
    assert error_reason(message) == "expected string or bytes-like object, got 'bool'"


def test_strips_fallback_cookies_and_error_marker():
    message = ("yt-dlp download failed with fallback firefox cookies: "
               "ERROR: [youtube] eMys566gEbg: Sorry, this content is age-restricted")
    assert error_reason(message) == "[youtube] eMys566gEbg: Sorry, this content is age-restricted"


def test_plain_error_is_unchanged():
    assert error_reason("HTTP 403 — cookies required") == "HTTP 403 — cookies required"


def test_uses_last_line_of_multiline_errors():
    message = "Download failed:\nERROR: HTTP Error 403: Forbidden"
    assert error_reason(message) == "HTTP Error 403: Forbidden"


def test_empty_falls_back():
    assert error_reason("") == "Unknown error"
    assert error_reason(None) == "Unknown error"


def test_other_engine_wrappers():
    assert error_reason("gallery-dl download failed: login required") == "login required"
    assert error_reason("cyberdrop-dl download failed: album not found") == "album not found"
