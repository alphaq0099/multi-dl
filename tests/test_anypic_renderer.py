"""Browser-engine selection without launching a real browser."""

import pytest

from anypic import renderer
from anypic.config import Config
from anypic.renderer import BrowserUnavailable, _launch_browser


class _Chromium:
    def __init__(self, failing=()):
        self.failing = set(failing)
        self.calls = []

    def launch(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("channel") in self.failing:
            raise RuntimeError(f"missing {kwargs.get('channel')}")
        return object()


class _PW:
    def __init__(self, failing=()):
        self.chromium = _Chromium(failing)


@pytest.fixture(autouse=True)
def reset_launch_state():
    renderer._LAUNCH_STATE.update(resolved=False, channel=None, error=None)
    yield
    renderer._LAUNCH_STATE.update(resolved=False, channel=None, error=None)


def _cfg(tmp_path, **browser):
    data = {"browser": {"enabled": True, "engine": "auto", "channel": "msedge"}}
    data["browser"].update(browser)
    return Config(data, tmp_path)


def test_launch_prefers_system_channel(tmp_path):
    pw = _PW()
    browser = _launch_browser(pw, _cfg(tmp_path))
    assert browser is not None
    assert pw.chromium.calls[0]["channel"] == "msedge"
    assert renderer._LAUNCH_STATE["channel"] == "msedge"


def test_launch_falls_back_to_bundled(tmp_path):
    pw = _PW(failing=("msedge",))
    browser = _launch_browser(pw, _cfg(tmp_path))
    assert browser is not None
    assert [c.get("channel") for c in pw.chromium.calls] == ["msedge", None]
    assert renderer._LAUNCH_STATE["channel"] is None


def test_launch_failure_is_cached(tmp_path):
    pw = _PW(failing=("msedge", None))
    with pytest.raises(BrowserUnavailable) as exc:
        _launch_browser(pw, _cfg(tmp_path))
    assert "No browser available" in str(exc.value)
    assert "playwright install chromium" in str(exc.value)

    with pytest.raises(BrowserUnavailable):
        _launch_browser(pw, _cfg(tmp_path))
    assert len(pw.chromium.calls) == 2  # second call used the cached error


def test_render_page_returns_disabled_reason_without_import(tmp_path):
    cfg = Config({"browser": {"enabled": False, "engine": "auto"}}, tmp_path)
    candidates, error = renderer.render_page("https://example.com", cfg)
    assert candidates == []
    assert error == "browser disabled"

    cfg = Config({"browser": {"enabled": True, "engine": "unknown"}}, tmp_path)
    candidates, error = renderer.render_page("https://example.com", cfg)
    assert candidates == []
    assert "not available" in error
