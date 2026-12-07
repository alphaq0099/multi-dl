"""Tests for the masked config preview."""

from core.config_preview import mask_config_text


def test_json_secrets_are_masked_and_other_values_kept(tmp_path):
    path = tmp_path / "gallery.json"
    path.write_text(
        '{"format": "best", "api_hash": "abc123", "nested": '
        '{"ndus_cookie": "def456", "workers": 3}}',
        encoding="utf-8",
    )
    text = mask_config_text(path)
    assert "abc123" not in text
    assert "def456" not in text
    assert "best" in text
    assert '"workers": 3' in text


def test_conf_credentials_are_masked(tmp_path):
    path = tmp_path / "yt-dlp.conf"
    path.write_text(
        "-f best\n--username alice\n--password hunter2\n--cookies cookies.txt\n",
        encoding="utf-8",
    )
    text = mask_config_text(path)
    assert "alice" not in text
    assert "hunter2" not in text
    assert "cookies.txt" in text


def test_missing_and_large_files(tmp_path):
    assert mask_config_text(tmp_path / "nope.conf") == "File not found."

    path = tmp_path / "big.conf"
    path.write_text("x" * 5000, encoding="utf-8")
    text = mask_config_text(path, limit=100)
    assert text.endswith("… (truncated)")
    assert len(text) <= 120
