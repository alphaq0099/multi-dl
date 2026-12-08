"""The no-argument `multi-dl` entry point respects general.default_interface."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from core.config import ConfigManager

ROOT = Path(__file__).resolve().parent.parent


def _load_cli():
    spec = importlib.util.spec_from_file_location("multi_dl_cli", ROOT / "multi-dl.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_command_sets_and_reports(tmp_path, capsys):
    cli = _load_cli()
    cm = ConfigManager(config_path=tmp_path / "config.json")

    cli.handle_default_command(cm, ["tui"])
    assert cm.default_interface == "tui"
    cli.handle_default_command(cm, ["cli"])
    assert cm.default_interface == "cli"
    assert "Interactive CLI" in capsys.readouterr().out

    cli.handle_default_command(cm, ["gui"])
    assert cm.default_interface == "cli"
    assert "Unknown interface" in capsys.readouterr().out


def test_main_no_args_uses_configured_default(tmp_path, monkeypatch):
    cli = _load_cli()
    cm = ConfigManager(config_path=tmp_path / "config.json")
    calls = []

    def fake_run(coroutine):
        calls.append("cli")
        coroutine.close()

    monkeypatch.setattr(cli, "ConfigManager", lambda: cm)
    monkeypatch.setattr(cli, "launch_tui", lambda demo=False: calls.append("tui"))
    monkeypatch.setattr(cli, "asyncio", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(cli.sys, "argv", ["multi-dl.py"])

    cm.set_path("default_interface", "tui")
    cli.main()
    assert calls == ["tui"]

    cm.set_path("default_interface", "cli")
    cli.main()
    assert calls == ["tui", "cli"]
