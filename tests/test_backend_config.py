"""Shared engine-config sandbox merge semantics."""

import json

from core.backend_config import load_modular_config


def test_missing_sandbox_is_a_noop(tmp_path):
    cfg = {"config_file": str(tmp_path / "missing.json")}
    load_modular_config(cfg, "configs/ignored.json")
    assert cfg == {"config_file": str(tmp_path / "missing.json")}


def test_merge_policy_controls_empty_overrides(tmp_path):
    sandbox = tmp_path / "engine.json"
    sandbox.write_text(json.dumps({
        "existing": 1,
        "empty": 2,
        "none": 3,
        "// comment": "ignored",
    }), encoding="utf-8")

    fill_only = {"config_file": str(sandbox), "existing": 10, "empty": "", "none": None}
    load_modular_config(fill_only, "ignored", override_empty=False)
    assert fill_only["existing"] == 10
    assert fill_only["empty"] == ""
    assert fill_only["none"] is None
    assert "// comment" not in fill_only

    override_empty = {"config_file": str(sandbox), "existing": 10, "empty": "", "none": None}
    load_modular_config(override_empty, "ignored", override_empty=True)
    assert override_empty["existing"] == 10
    assert override_empty["empty"] == 2
    assert override_empty["none"] == 3


def test_malformed_sandbox_is_logged_not_raised(tmp_path, caplog):
    sandbox = tmp_path / "bad.json"
    sandbox.write_text("{ not json", encoding="utf-8")
    cfg = {"config_file": str(sandbox)}
    with caplog.at_level("WARNING"):
        load_modular_config(cfg, "ignored", label="test-engine")
    assert cfg == {"config_file": str(sandbox)}
    assert "Could not read test-engine config" in caplog.text

def test_utf16_sandbox_is_logged_not_raised(tmp_path, caplog):
    sandbox = tmp_path / "utf16.json"
    sandbox.write_text('{"key": "value"}', encoding="utf-16")
    cfg = {"config_file": str(sandbox)}
    with caplog.at_level("WARNING"):
        load_modular_config(cfg, "ignored", label="utf16-engine")
    assert cfg == {"config_file": str(sandbox)}
    assert "Could not read utf16-engine config" in caplog.text
