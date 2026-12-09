"""AnyPic config isolation and portability regressions."""

import json
from pathlib import Path

from anypic.config import DEFAULTS, load_config
from anypic.gdl_bridge import _available
from anypic.renderer import _engine_available, resolve_channel


def test_load_config_does_not_touch_host_config(tmp_path):
    host = tmp_path / "config.json"
    host.write_text('{"sentinel": 1}', encoding="utf-8")
    before = host.read_bytes()

    cfg = load_config(
        project_root=tmp_path,
        overrides={"min_width": 400},
        read_config=False,
        write_defaults=False,
    )

    assert cfg.min_width == 400
    assert host.read_bytes() == before


def test_load_config_can_create_its_own_file_only(tmp_path):
    cfg_dir = tmp_path / "anypic"
    cfg_dir.mkdir()
    path = cfg_dir / "config.json"

    load_config(project_root=tmp_path, config_path=path, write_defaults=True)

    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["browser"]["channel"] == "auto"
    assert not (tmp_path / "config.json").exists()


def test_gallery_dl_defaults_are_portable():
    gallery = DEFAULTS["gallery_dl"]
    assert gallery["executable"] == "gallery-dl"
    assert gallery["config"] is None


def test_gallery_dl_resolution_uses_path_lookup(monkeypatch):
    from anypic.config import Config

    cfg = Config(
        {"gallery_dl": {"executable": "gallery-dl", "config": None}},
        Path("."),
    )
    monkeypatch.setattr("anypic.gdl_bridge.shutil.which", lambda name: "/usr/bin/gallery-dl")
    exe, conf = _available(cfg)
    assert exe == "/usr/bin/gallery-dl"
    assert conf is None


def test_browser_channel_resolution(monkeypatch):
    assert resolve_channel("chromium") is None
    assert resolve_channel("msedge") == "msedge"
    assert resolve_channel("chrome") == "chrome"

    monkeypatch.setattr("anypic.renderer.sys.platform", "win32")
    monkeypatch.setattr("anypic.renderer.edge_installed", lambda: True)
    monkeypatch.setattr("anypic.renderer.chrome_installed", lambda: False)
    assert resolve_channel("auto") == "msedge"

    monkeypatch.setattr("anypic.renderer.edge_installed", lambda: False)
    monkeypatch.setattr("anypic.renderer.chrome_installed", lambda: True)
    assert resolve_channel("auto") == "chrome"


def test_browser_engine_availability(tmp_path):
    from anypic.config import Config

    base = {"browser": {"enabled": True, "engine": "auto"}}
    assert _engine_available(Config(base, tmp_path))[0] is True
    assert _engine_available(Config(
        {"browser": {"enabled": False, "engine": "auto"}}, tmp_path))[1] == "browser disabled"
    assert _engine_available(Config(
        {"browser": {"enabled": "false", "engine": "auto"}}, tmp_path))[1] == "browser disabled"
    assert _engine_available(Config(
        {"browser": {"enabled": True, "engine": "none"}}, tmp_path))[1] == "browser engine disabled"
    for engine in ("moli", "camoufox", "scrapling"):
        assert _engine_available(Config(
            {"browser": {"enabled": True, "engine": engine}}, tmp_path))[0] is True
    assert "not available" in _engine_available(Config(
        {"browser": {"enabled": True, "engine": "unknown"}}, tmp_path))[1]
