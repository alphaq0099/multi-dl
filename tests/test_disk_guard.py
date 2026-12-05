"""Disk-space preflight in the dispatcher."""

from types import SimpleNamespace

import pytest

from core.archive import ArchiveManager
from core.config import ConfigManager
from core.dispatcher import QueueDispatcher
from core.models import ArchiveEntry, MediaType, TaskStatus
from core.queue_manager import QueueManager
from core.terminal import MultiBarManager


class _Backend:
    name = "fake"
    config = {}

    def __init__(self, path):
        self._path = path

    async def download(self, task, progress_callback=None):
        return ArchiveEntry(
            url=task.url, file_path=str(self._path), file_name=self._path.name,
            backend="fake", file_size=1, media_type=MediaType.VIDEO,
        )

    async def close(self):
        pass


class _Router:
    def __init__(self, path):
        self._backend = _Backend(path)
        self.backends = {"fake": self._backend}

    def route(self, url, backend_override=None):
        return self._backend


def _dispatcher(tmp_path, min_free_mb):
    cfg = ConfigManager(config_path=tmp_path / "config.json")
    cfg.update_many({
        "general.download_dir": str(tmp_path / "downloads"),
        "general.organize_by_backend": False,
        "general.organize_by_site": False,
        "general.min_free_space_mb": min_free_mb,
    })
    media = tmp_path / "video.mp4"
    media.write_bytes(b"x")
    queue = QueueManager(tmp_path / "queue.json")
    archive = ArchiveManager(tmp_path / "archive.db")
    dispatcher = QueueDispatcher(config=cfg, queue_manager=queue, archive=archive,
                                 router=_Router(media))
    item = queue.add("https://example.com/a.mp4", backend="fake")
    return dispatcher, queue, item


@pytest.mark.asyncio
async def test_low_disk_space_fails_the_item(tmp_path, monkeypatch):
    dispatcher, queue, item = _dispatcher(tmp_path, min_free_mb=100)
    monkeypatch.setattr("core.dispatcher.shutil.disk_usage",
                        lambda path: SimpleNamespace(total=10 * 1024 ** 2, used=10 * 1024 ** 2, free=1024))

    ok, _skipped, _size, err, _path = await dispatcher._execute_item(
        item, 1, MultiBarManager(max_slots=1, is_tty=False))

    assert ok is False
    assert "Insufficient disk space" in (err or "")
    assert queue.get_item(item.id).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_enough_disk_space_allows_the_download(tmp_path, monkeypatch):
    dispatcher, queue, item = _dispatcher(tmp_path, min_free_mb=1)
    monkeypatch.setattr("core.dispatcher.shutil.disk_usage",
                        lambda path: SimpleNamespace(total=10 ** 10, used=0, free=10 ** 9))

    ok, _skipped, _size, err, _path = await dispatcher._execute_item(
        item, 1, MultiBarManager(max_slots=1, is_tty=False))

    assert ok is True and err is None
    assert queue.get_item(item.id).status == TaskStatus.COMPLETED
