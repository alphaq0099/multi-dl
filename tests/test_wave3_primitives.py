"""Tests for shared Wave 3 primitives: batch renderer, media typing, runtime overrides."""

import pytest

from core.config import ConfigManager
from core.formatting import format_bytes
from core.media import detect_media_type
from core.models import MediaType
from core.terminal import Style


def test_style_interactive_override():
    before = Style.is_interactive()
    try:
        Style.set_interactive(False)
        assert Style.is_interactive() is False
        Style.set_interactive(True)
        assert Style.is_interactive() is True
        Style.set_interactive(None)
        assert Style.is_interactive() is before
    finally:
        Style.set_interactive(None)


@pytest.mark.parametrize("value,expected", [
    (None, "??"),
    (-1, "??"),
    (0, "0.00 B"),
    (1023, "1023.00 B"),
    (1024, "1.00 KB"),
    (1024 ** 2, "1.00 MB"),
    (1024 ** 4, "1.00 TB"),
])
def test_shared_format_bytes(value, expected):
    assert format_bytes(value) == expected


def test_dual_line_batch_tracker_renders_off_tty(capsys):
    from core.batch_render import DualLineBatchTracker

    class _Tracker(DualLineBatchTracker):
        BATCH_COLOR = Style.MAGENTA

    tracker = _Tracker(total_files=2)
    tracker._is_tty = False
    tracker.update_file("video.mp4", downloaded=50, total=100, speed=10.0, eta=30)
    tracker.finish_file("video.mp4", final_size=100)
    tracker.finish()

    out = capsys.readouterr().out
    assert "BATCH" in out
    assert "1/2 files" in out
    assert _Tracker.BATCH_COLOR is Style.MAGENTA

    from backends.telegram_backend import _TelegramBatchTracker
    from backends.terabox_backend import _TeraboxBatchTracker

    assert _TeraboxBatchTracker.BATCH_COLOR is Style.MAGENTA
    assert _TelegramBatchTracker.BATCH_COLOR is Style.BLUE


def test_shared_media_type_map_is_a_superset_of_both_engines():
    # TeraBox previously recognized epub; cyberdrop recognized tiff/cbz/cbr.
    assert detect_media_type("book.epub") == MediaType.DOCUMENT
    assert detect_media_type("photo.tiff") == MediaType.IMAGE
    assert detect_media_type("comic.cbz") == MediaType.DOCUMENT
    assert detect_media_type("archive.cbr") == MediaType.DOCUMENT
    assert detect_media_type("unknown.zzzz") == MediaType.UNKNOWN


def test_set_runtime_does_not_persist(tmp_path):
    import json

    cfg_file = tmp_path / "config.json"
    cm = ConfigManager(config_path=cfg_file)
    before = cfg_file.read_text(encoding="utf-8")

    cm.set_runtime("general", "play_sound", False)

    assert cm.get("general", "play_sound") is False
    # An explicit save must still not leak the runtime override to disk.
    cm.save()
    assert cfg_file.read_text(encoding="utf-8") == before

    # Saving an unrelated key also leaves the override off disk.
    cm.update_many({"general.download_dir": "elsewhere"})
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["general"]["download_dir"] == "elsewhere"
    assert persisted["general"]["play_sound"] is True

    # A real update of the overridden key supersedes the runtime override.
    cm.update_many({"general.play_sound": False})
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["general"]["play_sound"] is False
    assert cm.get("general", "play_sound") is False

    # The public set_path API must persist a real change too.
    cm.set_runtime("general", "notifications", False)
    cm.set_path("general.notifications", False)
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["general"]["notifications"] is False

    # A transient invalid override must not block unrelated saves.
    cm.set_runtime("general", "notifications", "not-a-bool")
    cm.update_many({"general.download_dir": "elsewhere-2"})
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["general"]["download_dir"] == "elsewhere-2"
    assert persisted["general"]["notifications"] is False

    # set_runtime normalizes hyphen/underscore spelling to the canonical key.
    cm.set_runtime("general", "play-sound", True)
    assert cm.get("general", "play_sound") is True
    cm.set_path("general.play_sound", False)
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["general"]["play_sound"] is False


def test_silence_run_notifications(tmp_path):
    import importlib

    multi_dl = importlib.import_module("multi-dl")

    cm = ConfigManager(config_path=tmp_path / "config.json")
    assert cm.get("general", "notifications") is True
    multi_dl.silence_run_notifications(cm, {"no_sound": True})
    assert cm.get("general", "notifications") is False
    assert cm.get("general", "play_sound") is False

    other = ConfigManager(config_path=tmp_path / "other-config.json")
    multi_dl.silence_run_notifications(other, {"no_sound": False})
    assert other.get("general", "notifications") is True
