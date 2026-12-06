"""Headless smoke tests for the Textual TUI (real queue, no dispatcher)."""

import asyncio

import pytest
from textual.widgets import ContentSwitcher, DataTable, Tabs

from core.archive import ArchiveManager
from core.config import ConfigManager
from core.dispatcher import QueueDispatcher
from core.models import ArchiveEntry, MediaType, TaskStatus
from core.queue_manager import QueueManager
from tui.app import MultiDlTui, _classify_links


def make_app(tmp_path, *, run_dispatcher=False):
    config = ConfigManager(tmp_path / "config.json")
    queue = QueueManager(tmp_path / "queue.json")
    archive = ArchiveManager(tmp_path / "archive.db")
    app = MultiDlTui(config=config, queue_manager=queue, archive=archive,
                     run_dispatcher=run_dispatcher)
    return app, queue


class _FakeBackend:
    name = "fake"
    config = {}

    def __init__(self, path):
        self._path = path

    async def download(self, task, progress_callback=None):
        return ArchiveEntry(
            url=task.url, file_path=str(self._path), file_name=self._path.name,
            backend="fake", file_size=1, media_type=MediaType.IMAGE,
        )

    async def close(self):
        pass


class _FakeRouter:
    def __init__(self, path):
        self.backend = _FakeBackend(path)
        self.backends = {"fake": self.backend}

    def route(self, url, backend_override=None):
        return self.backend


@pytest.mark.asyncio
async def test_tui_boots_and_switches_tabs(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        tabs = app.query_one(Tabs)
        assert tabs.active == "nav-add"
        app.action_activate("tab-queue")
        await pilot.pause()
        assert tabs.active == "nav-queue"
        assert app.query_one(ContentSwitcher).current == "tab-queue"


@pytest.mark.asyncio
async def test_tui_adds_public_links_and_blocks_private(tmp_path):
    app, queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        added = await app._ingest(["https://example.com/a.jpg"], start_now=False)
        assert added == ["https://example.com/a.jpg"]
        assert queue.count_remaining() == 1
        assert app._runner is None  # Add must not start the batch

        await app._refresh_queue()
        table = app.query_one("#queue-table", DataTable)
        assert table.row_count == 1

        blocked = await app._ingest(["http://127.0.0.1/metadata"], start_now=False)
        assert blocked == []
        assert queue.count_remaining() == 1


@pytest.mark.asyncio
async def test_tui_retries_failed_items(tmp_path):
    app, queue = make_app(tmp_path)
    item = queue.add("https://example.com/fail.jpg")
    queue.mark_status(item.id, TaskStatus.FAILED, error="HTTP 403")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        await app._refresh_failed()
        failed_table = app.query_one("#failed-table", DataTable)
        assert failed_table.row_count == 1

        await app._retry_failed()
        assert queue.get_item(item.id).status == TaskStatus.QUEUED

@pytest.mark.asyncio
async def test_tui_runs_a_real_batch_through_the_dispatcher(tmp_path):
    config = ConfigManager(tmp_path / "config.json")
    config.update_many({
        "general.download_dir": str(tmp_path / "downloads"),
        "general.organize_by_backend": False,
        "general.organize_by_site": False,
        "general.min_free_space_mb": 0,
    })
    queue = QueueManager(tmp_path / "queue.json")
    archive = ArchiveManager(tmp_path / "archive.db")
    media = tmp_path / "image.jpg"
    media.write_bytes(b"x")
    router = _FakeRouter(media)
    dispatcher = QueueDispatcher(config=config, queue_manager=queue, archive=archive, router=router)
    app = MultiDlTui(config=config, queue_manager=queue, archive=archive,
                     router=router, dispatcher=dispatcher, run_dispatcher=True)

    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        added = await app._ingest(["https://example.com/image.jpg"], start_now=True)
        assert added
        assert app._runner is not None
        await asyncio.wait_for(app._runner, timeout=20)
        await pilot.pause()

    items = queue.list_all()
    assert len(items) == 1
    assert items[0].status == TaskStatus.COMPLETED


def test_filter_classification_matches_link_kind():
    assert _classify_links(["https://i.redd.it/x.jpeg"]) == {"image"}
    assert _classify_links(["https://www.youtube.com/watch?v=x"]) == {"video"}
    assert _classify_links(["https://example.com/page"]) == {"unknown"}
