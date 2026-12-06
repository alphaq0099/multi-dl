"""Tests for the named saved-link lists."""

import pytest

from core import saved_links


def test_sanitize_name_adds_extension_and_strips_bad_characters():
    assert saved_links.sanitize_name("  my list  ") == "my list.txt"
    assert saved_links.sanitize_name("batch.txt") == "batch.txt"
    assert saved_links.sanitize_name("a/b\\c:d") == "abcd.txt"
    with pytest.raises(ValueError):
        saved_links.sanitize_name("   ")
    with pytest.raises(ValueError):
        saved_links.sanitize_name("..")


def test_append_save_dedupes_and_creates(tmp_path):
    added, skipped = saved_links.append_save(
        "later", ["https://a/1.jpg", "https://a/2.jpg", "https://a/1.jpg"], tmp_path)
    assert (added, skipped) == (2, 1)

    added, skipped = saved_links.append_save(
        "later.txt", ["https://a/2.jpg", "https://a/3.jpg"], tmp_path)
    assert (added, skipped) == (1, 1)

    assert saved_links.read_save("later", tmp_path) == [
        "https://a/1.jpg", "https://a/2.jpg", "https://a/3.jpg"]
    assert (tmp_path / "later.txt").read_text(encoding="utf-8").endswith("\n")


def test_list_saves_reports_counts(tmp_path):
    saved_links.append_save("b", ["https://b/1", "https://b/2"], tmp_path)
    saved_links.append_save("a", ["https://a/1"], tmp_path)
    saves = saved_links.list_saves(tmp_path)
    assert [save.name for save in saves] == ["a", "b"]
    assert [save.count for save in saves] == [1, 2]


def test_read_missing_save_is_empty(tmp_path):
    assert saved_links.read_save("nope", tmp_path) == []
    assert saved_links.list_saves(tmp_path) == []
