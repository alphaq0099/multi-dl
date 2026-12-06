"""Hardening tests for atomic persistence."""

import os

import pytest

from core import storage


def test_atomic_text_write_retries_transient_permission_error(tmp_path, monkeypatch):
    calls = []
    real_replace = os.replace

    def flaky(source, target):
        calls.append((source, target))
        if len(calls) < 3:
            raise PermissionError(5, "Access is denied", str(source), str(target))
        return real_replace(source, target)

    monkeypatch.setattr(storage.os, "replace", flaky)
    target = tmp_path / "state.json"
    storage.atomic_text_write(target, '{"ok": true}')

    assert target.read_text(encoding="utf-8") == '{"ok": true}'
    assert len(calls) == 3
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_text_write_raises_after_persistent_failure(tmp_path, monkeypatch):
    def denied(source, target):
        raise PermissionError(5, "Access is denied", str(source), str(target))

    monkeypatch.setattr(storage.os, "replace", denied)
    monkeypatch.setattr(storage, "_REPLACE_RETRY_TIMEOUT", 0.05)
    target = tmp_path / "state.json"

    with pytest.raises(PermissionError):
        storage.atomic_text_write(target, "data")

    assert not target.exists()
    assert list(tmp_path.glob("*.tmp")) == []
