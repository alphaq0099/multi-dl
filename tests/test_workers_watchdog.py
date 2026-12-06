"""Watchdog diagnostics for run_blocking cancellation joins."""

import asyncio
import logging
import threading

import pytest

import core.workers as workers
from core.workers import run_blocking


@pytest.mark.asyncio
async def test_slow_join_logs_diagnostic_warning(monkeypatch, caplog):
    monkeypatch.setattr(workers, "SLOW_JOIN_WARN_SECONDS", 0.05)
    release = threading.Event()

    def stuck_worker():
        release.wait(5)

    task = asyncio.create_task(run_blocking(stuck_worker))
    await asyncio.sleep(0.01)
    task.cancel()
    # Release the worker shortly after the watchdog threshold fires.
    asyncio.get_running_loop().call_later(0.2, release.set)

    with caplog.at_level(logging.WARNING, logger="core.workers"):
        with pytest.raises(asyncio.CancelledError):
            await task

    assert any("still stopping" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_fast_join_does_not_warn(monkeypatch, caplog):
    monkeypatch.setattr(workers, "SLOW_JOIN_WARN_SECONDS", 5.0)
    release = threading.Event()

    def quick_worker():
        release.wait(5)

    task = asyncio.create_task(run_blocking(quick_worker))
    await asyncio.sleep(0.01)
    task.cancel()
    asyncio.get_running_loop().call_later(0.05, release.set)

    with caplog.at_level(logging.WARNING, logger="core.workers"):
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not any("still stopping" in rec.getMessage() for rec in caplog.records)
