"""Headless smoke tests for the Textual TUI (real queue, no dispatcher)."""

import asyncio
import sys
import threading
from pathlib import Path

import pytest
from textual import events
from textual.widgets import (
    Button, ContentSwitcher, DataTable, Input, OptionList, Static, Tab, Tabs,
)
from textual.coordinate import Coordinate
from textual.css.query import NoMatches

from core import saved_links
from core.archive import ArchiveManager
from core.config import ConfigManager
from core.dispatcher import QueueDispatcher
from core.models import ArchiveEntry, BatchSummaryReport, MediaType, TaskStatus
from core.queue_manager import QueueManager
from tui.app import DownloadCard, LinkInput, MultiDlTui, QueueTable, _classify_links, _engine_color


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
        assert [tab.label.plain for tab in app.query(Tab)] == [
            "Add Links", "Downloads", "Queue", "Failed", "Archived", "Settings"]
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


async def _wait_until(predicate, timeout: float = 5.0) -> bool:
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.mark.asyncio
async def test_enter_adds_space_separated_links_and_ctrl_j_breaks_line(tmp_path):
    app, queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        area = app.query_one("#link-input", LinkInput)
        area.focus()
        area.text = "https://example.com/a.jpg https://example.com/b.jpg"
        await pilot.pause()
        assert "2 link(s) detected" in str(app.query_one("#add-preview", Static).content)

        await pilot.press("enter")
        assert await _wait_until(lambda: queue.count_remaining() == 2)
        assert await _wait_until(lambda: area.text == "")

        area.text = "https://example.com/c.jpg"
        area.move_cursor((0, len(area.text)))
        await pilot.pause()
        await pilot.press("shift+enter")
        await pilot.pause()
        assert area.text.endswith("\n")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert area.text.endswith("\n\n")
        assert queue.count_remaining() == 2  # line breaks must not submit


@pytest.mark.asyncio
async def test_queue_columns_host_and_no_removed_controls(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://www.example.com/a.jpg")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        table = app.query_one("#queue-table", QueueTable)
        assert [str(column.label) for column in table.columns.values()] == [
            "#", "Engine", "Link", "Host", "Destination", "Priority",
        ]
        for selector in ("#queue-detail", "#btn-queue-clear"):
            with pytest.raises(NoMatches):
                app.query_one(selector)
        await app._refresh_queue()
        assert table.row_count == 1
        assert str(table.get_cell_at(Coordinate(0, 3))) == "example.com"


@pytest.mark.asyncio
async def test_queue_columns_fit_narrow_terminal_without_hscroll(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://www.knowyourmeme.com/photos/123")
    async with app.run_test(size=(96, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-queue")
        await pilot.pause()
        await app._refresh_queue()
        table = app.query_one("#queue-table", QueueTable)
        assert [str(column.label) for column in table.columns.values()] == [
            "#", "Engine", "Link", "Host", "Destination", "Priority",
        ]
        assert table.virtual_size.width <= table.scrollable_content_region.width


@pytest.mark.asyncio
async def test_queue_priority_moves_to_top_and_bottom(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://example.com/a.jpg")
    queue.add("https://example.com/b.jpg")
    third = queue.add("https://example.com/c.jpg")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        await app._refresh_queue()
        table = app.query_one("#queue-table", QueueTable)
        await app._move_priority(third.id, to_top=True)
        assert table.coordinate_to_cell_key(Coordinate(0, 0)).row_key.value == third.id
        await app._move_priority(third.id, to_top=False)
        last = table.row_count - 1
        assert table.coordinate_to_cell_key(Coordinate(last, 0)).row_key.value == third.id


@pytest.mark.asyncio
async def test_priority_cell_click_moves_item_top_then_bottom(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://example.com/a.jpg")
    target = queue.add("https://example.com/b.jpg")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-queue")
        await pilot.pause()
        await app._refresh_queue()
        table = app.query_one("#queue-table", QueueTable)

        region = table._get_cell_region(Coordinate(1, 5))
        await pilot.click("#queue-table", offset=(region.x + 1, region.y))
        assert await _wait_until(
            lambda: table.row_count
            and table.coordinate_to_cell_key(Coordinate(0, 0)).row_key.value == target.id)

        region = table._get_cell_region(Coordinate(0, 5))
        await pilot.click("#queue-table", offset=(region.x + region.width - 2, region.y))
        assert await _wait_until(
            lambda: table.coordinate_to_cell_key(
                Coordinate(table.row_count - 1, 0)).row_key.value == target.id)




def test_engine_colors_match_the_cli_palette():
    assert _engine_color("yt-dlp") == "#f87171"
    assert _engine_color("gallery-dl") == "#fbbf24"
    assert _engine_color("telegram-dl") == "#60a5fa"
    assert _engine_color("terabox-dl") == "#22d3ee"
    assert _engine_color("cyberdrop-dl") == "#e879f9"
    assert _engine_color("anypic-dl") == "#4ade80"
    assert _engine_color("unknown-engine") == _engine_color(None)


@pytest.mark.asyncio
async def test_download_card_uses_engine_color(tmp_path):
    from textual.color import Color

    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        sid = app.tracker.assign_slot("demo", "yt-dlp", "https://youtu.be/x")
        app.tracker.update_slot(sid, percent=12.0, phase="downloading")
        await app._refresh_downloads()
        await pilot.pause()
        card = app.query_one(".download-card")
        assert card.styles.border_left[1] == Color.parse(_engine_color("yt-dlp"))
        title = card.query_one(".dl-title", Static)
        assert _engine_color("yt-dlp") in str(title.content)
        from textual.widgets._progress_bar import Bar
        bar = card.query_one(Bar)
        assert "#f87171" in str(bar.get_component_rich_style("bar--bar").color)
        pct = card.query_one(".dl-pct", Static)
        assert "#f87171" in str(pct.content)
        assert card.styles.background_tint.a > 0


@pytest.mark.asyncio
async def test_demo_mode_seeds_cards_without_downloads():
    app = MultiDlTui(demo=True)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert len(app.query(".download-card")) == 3
        statuses = [str(widget.content) for widget in app.query(".dl-status")]
        assert any("PO-TOKEN" in status for status in statuses)
        assert app.run_dispatcher is False
        assert app._runner is None


@pytest.mark.asyncio
async def test_long_download_title_keeps_the_count_visible(tmp_path):
    app, _queue = make_app(tmp_path)
    long_name = "a-rather-long-file-name-that-keeps-going-" + "x" * 160 + ".mp4"
    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-downloads")
        await pilot.pause()
        sid = app.tracker.assign_slot("long", "yt-dlp", "https://youtu.be/x")
        app.tracker.update_slot(
            sid, percent=10.0, phase="resolving", title="Gallery title",
            file_name=long_name, file_index=2, total_files=9,
            extractor="nhentai", status_message="Fetching next file",
        )
        await app._refresh_downloads()
        await pilot.pause()
        card = app.query_one(".download-card")
        title = card.query_one(".dl-title", Static)
        file_widget = card.query_one(".dl-file", Static)
        count = card.query_one(".dl-count", Static)
        assert "Gallery title" in str(title.content)
        assert "nhentai" in str(title.content)
        assert str(file_widget.content) == long_name
        status = card.query_one(".dl-status", Static)
        assert "Fetching next file" in str(status.content)
        assert "2/9" in str(count.content)
        assert "#f87171" in str(count.content)
        assert count.region.width > 0
        assert title.region.y < file_widget.region.y
        assert file_widget.region.y == count.region.y
        assert count.region.right <= file_widget.region.x


@pytest.mark.asyncio
async def test_download_card_bar_spans_full_width_and_file_follows_count(tmp_path):
    from textual.widgets._progress_bar import Bar

    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-downloads")
        await pilot.pause()
        sid = app.tracker.assign_slot(
            "cdn", "cyberdrop-dl", "https://example.com/a")
        app.tracker.update_slot(
            sid, percent=100.0, downloaded=3921674, total=3921674,
            speed=966060, title="mega CelinexRen",
            status_message="by @onlyfans_access (telegram) 1634.jpg",
            file_index=18, total_files=18,
        )
        await app._refresh_downloads()
        await pilot.pause()
        card = app.query_one(".download-card")
        bar = card.query_one(".dl-bar")
        inner_bar = bar.query_one(Bar)
        assert inner_bar.region.width == bar.region.width
        count = card.query_one(".dl-count", Static)
        file_widget = card.query_one(".dl-file", Static)
        status = card.query_one(".dl-status", Static)
        assert "by @onlyfans_access" in str(file_widget.content)
        assert str(status.content) == ""
        assert count.region.right <= file_widget.region.x
        assert file_widget.region.x - count.region.right <= 2


@pytest.mark.asyncio
async def test_download_and_enter_request_autostart(tmp_path, monkeypatch):
    calls = []

    async def fake_add(self, *, start_now):
        calls.append(start_now)

    monkeypatch.setattr(MultiDlTui, "_add_from_input", fake_add)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        await pilot.click("#btn-download")
        await pilot.pause()
        app.query_one("#link-input", LinkInput).focus()
        await pilot.press("enter")
        await pilot.pause()
    assert calls == [True, True]


@pytest.mark.asyncio
async def test_save_for_later_appends_without_queueing(tmp_path, monkeypatch):
    monkeypatch.setattr("tui.app.list_saves", lambda: [])
    monkeypatch.setattr(
        "tui.app.append_save",
        lambda name, urls: saved_links.append_save(name, urls, tmp_path))
    app, queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.query_one("#link-input").text = "https://example.com/a.jpg"
        await pilot.pause()
        app.action_save_later()
        await pilot.pause()
        app.screen.query_one("#save-name", Input).value = "later"
        await pilot.click("#save-ok")
        assert await _wait_until(lambda: (tmp_path / "later.txt").exists())
    text = (tmp_path / "later.txt").read_text(encoding="utf-8")
    assert "https://example.com/a.jpg" in text
    assert queue.count_remaining() == 0


@pytest.mark.asyncio
async def test_load_save_queues_and_skips_active_duplicates(tmp_path, monkeypatch):
    saved_links.append_save(
        "batch", ["https://example.com/a.jpg", "https://example.com/b.jpg"], tmp_path)
    monkeypatch.setattr(
        "tui.app.read_save",
        lambda name: saved_links.read_save(name, tmp_path))
    app, queue = make_app(tmp_path)
    queue.add("https://example.com/a.jpg")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        await app._load_saved("batch")
        assert queue.count_remaining() == 2


@pytest.mark.asyncio
async def test_right_click_and_ctrl_v_paste(tmp_path, monkeypatch):
    monkeypatch.setattr("tui.app.get_clipboard_text",
                        lambda: "https://example.com/paste.jpg")
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        area = app.query_one("#link-input", LinkInput)
        area.focus()
        right_click = events.MouseDown(
            area, x=3, y=2, delta_x=0, delta_y=0, button=3,
            shift=False, meta=False, ctrl=False,
        )
        area.post_message(right_click)
        await pilot.pause()
        assert area.text == "https://example.com/paste.jpg\n"
        assert area.cursor_location == (1, 0)
        area.post_message(events.MouseDown(
            area, x=3, y=2, delta_x=0, delta_y=0, button=3,
            shift=False, meta=False, ctrl=False,
        ))
        await pilot.pause()
        assert area.text == (
            "https://example.com/paste.jpg\n"
            "https://example.com/paste.jpg\n"
        )
        assert area.cursor_location == (2, 0)
        # Clipboard text that already ends with a newline shouldn't add a blank line.
        monkeypatch.setattr("tui.app.get_clipboard_text",
                            lambda: "https://example.com/with-nl.jpg\n")
        area.text = ""
        area.post_message(events.MouseDown(
            area, x=3, y=2, delta_x=0, delta_y=0, button=3,
            shift=False, meta=False, ctrl=False,
        ))
        await pilot.pause()
        assert area.text == "https://example.com/with-nl.jpg\n"
        assert area.cursor_location == (1, 0)
        area.text = ""
        await pilot.press("ctrl+v")
        await pilot.pause()
        assert "https://example.com/with-nl.jpg" in area.text


@pytest.mark.asyncio
async def test_pause_resume_flags_and_unknown_cancel(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        dispatcher = app.dispatcher
        assert dispatcher.is_paused is False
        dispatcher.pause()
        assert dispatcher.is_paused is True
        dispatcher.resume()
        assert dispatcher.is_paused is False
        assert dispatcher.cancel_item("missing-item") is False


@pytest.mark.asyncio
async def test_clicking_a_card_selects_it(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-downloads")
        await pilot.pause()
        sid = app.tracker.assign_slot("card", "yt-dlp", "https://youtu.be/x")
        app.tracker.update_slot(sid, percent=10.0, phase="downloading")
        await app._refresh_downloads()
        assert await _wait_until(lambda: len(app.query(".download-card")) == 1)
        await pilot.pause()
        card = app.query_one(".download-card")
        app.post_message(DownloadCard.Selected(sid))
        await pilot.pause()
        assert app._selected_slot == sid
        assert "-selected" not in card.classes  # selection is the bright left bar
        assert str(card.styles.border_left[1]) != ""


@pytest.mark.asyncio
async def test_queue_actions_expose_load_save_and_resume(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert app.query_one("#btn-queue-load", Button).label.plain == "Load Save"
        assert app.query_one("#btn-queue-start", Button).label.plain == "Resume"
        assert "Save For Later" in str(app.query_one("#btn-save-later", Button).label)
        assert "Download" in str(app.query_one("#btn-download", Button).label)


@pytest.mark.asyncio
async def test_download_starts_the_runner(tmp_path, monkeypatch):
    app, _queue = make_app(tmp_path, run_dispatcher=False)
    app.run_dispatcher = True
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_run(*, quiet=True, tracker=None):
        started.set()
        await release.wait()

    monkeypatch.setattr(app.dispatcher, "run", fake_run)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.query_one("#link-input").text = "https://example.com/a.jpg"
        await pilot.pause()
        await pilot.click("#btn-download")
        assert await _wait_until(started.is_set)
        assert app._runner is not None
        release.set()


@pytest.mark.asyncio
async def test_add_actions_stay_inside_content_at_small_size(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.pause()
        app.query_one("#link-input").text = "https://example.com/a.jpg"
        await pilot.pause()
        actions = app.query_one("#add-actions").region
        content = app.query_one("#content").region
        assert actions.bottom <= content.bottom - 1  # content border row
        assert app.query_one("#add-preview").display is True


@pytest.mark.asyncio
async def test_empty_hints_are_hidden_and_buttons_have_no_tooltips(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert app.query_one("#add-preview").display is False
        assert app.query_one("#last-used").display is False
        for button in app.query(Button):
            assert button.tooltip is None


@pytest.mark.asyncio
async def test_only_the_newest_notification_is_kept(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.notify("first")
        app.notify("second")
        await pilot.pause()
        assert len(app._notifications) == 1
        assert "second" in next(iter(app._notifications)).message


@pytest.mark.asyncio
async def test_failed_table_fits_and_truncates_long_errors(tmp_path):
    app, queue = make_app(tmp_path)
    item = queue.add("https://example.com/fail.jpg")
    queue.mark_status(
        item.id, TaskStatus.FAILED,
        error="yt-dlp download failed with fallback firefox cookies: " + "x" * 300)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-failed")
        await pilot.pause()
        await app._refresh_failed()
        table = app.query_one("#failed-table", DataTable)
        assert [str(column.label) for column in table.columns.values()] == [
            "#", "Engine", "Link", "Error"]
        assert table.virtual_size.width <= table.scrollable_content_region.width
        cell = str(table.get_cell_at(Coordinate(0, 3)))
        assert cell.endswith("...")
        assert len(cell) <= (app._failed_widths or {})["error"]


@pytest.mark.asyncio
async def test_failed_actions_order_and_details_modal(tmp_path):
    from tui.app import FailureDetailsModal

    app, queue = make_app(tmp_path)
    item = queue.add("https://example.com/fail.jpg")
    queue.mark_status(
        item.id, TaskStatus.FAILED,
        error="HTTP 403 Forbidden: " + "x" * 200)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-failed")
        await pilot.pause()
        await app._refresh_failed()
        await pilot.pause()
        labels = [str(button.label) for button in
                  app.query("#tab-failed .actions Button")]
        assert labels == ["Clear failed", "Details", "Retry all", "Retry selected"]

        table = app.query_one("#failed-table", DataTable)
        table.move_cursor(row=0)
        await pilot.pause()
        await pilot.click("#btn-failed-details")
        await pilot.pause()
        assert isinstance(app.screen, FailureDetailsModal)
        error = app.screen.query_one("#details-reason", Static)
        assert "HTTP 403 Forbidden" in str(error.content)
        assert "x" * 100 in str(error.content)


@pytest.mark.asyncio
async def test_clear_failed_removes_the_rows(tmp_path):
    app, queue = make_app(tmp_path)
    for index in range(2):
        item = queue.add(f"https://example.com/{index}.jpg")
        queue.mark_status(item.id, TaskStatus.FAILED, error="boom")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-failed")
        await pilot.pause()
        await app._refresh_failed()
        table = app.query_one("#failed-table", DataTable)
        assert table.row_count == 2
        await app._clear_failed()
        await pilot.pause()
        assert queue.list_all() == []
        assert table.row_count == 0


@pytest.mark.asyncio
async def test_archive_table_fits_truncates_and_shows_entries(tmp_path):
    app, _queue = make_app(tmp_path)
    app.archive.add_entry(ArchiveEntry(
        url="https://example.com/" + "u" * 120,
        file_path=str(tmp_path / "file.jpg"),
        file_name="a-very-long-archive-file-name-" + "x" * 120 + ".jpg",
        backend="gallery-dl", file_size=1_234_567, source_site="example-site",
        media_type=MediaType.IMAGE,
    ))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-archive")
        await pilot.pause()
        await app._refresh_archive()
        table = app.query_one("#archive-table", DataTable)
        assert [str(column.label) for column in table.columns.values()] == [
            "File", "Engine", "Site", "Size", "Downloaded"]
        assert table.virtual_size.width <= table.scrollable_content_region.width
        file_cell = str(table.get_cell_at(Coordinate(0, 0)))
        assert file_cell.endswith("...")
        assert not app.query_one("#archive-empty").display
        search = app.query_one("#archive-search", Input)
        refresh = app.query_one("#btn-archive-refresh", Button)
        assert search.region.y == refresh.region.y


@pytest.mark.asyncio
async def test_archive_empty_state(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-archive")
        await pilot.pause()
        await app._refresh_archive()
        assert app.query_one("#archive-table", DataTable).row_count == 0
        assert app.query_one("#archive-empty", Static).display is True


@pytest.mark.asyncio
async def test_archive_refits_after_the_tab_gets_its_width(tmp_path):
    app, _queue = make_app(tmp_path)
    app.archive.add_entry(ArchiveEntry(
        url="https://example.com/a", file_path=str(tmp_path / "a.jpg"),
        file_name="a-very-long-archive-name-" + "x" * 90 + ".jpg",
        backend="gallery-dl", file_size=1000, source_site="example",
        media_type=MediaType.IMAGE,
    ))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-archive")
        await asyncio.sleep(0.7)
        await pilot.pause()
        table = app.query_one("#archive-table", DataTable)
        assert app._archive_widths["file"] > 48
        assert table.virtual_size.width <= table.scrollable_content_region.width


@pytest.mark.asyncio
async def test_archive_loads_50_then_more_incrementally(tmp_path):
    app, _queue = make_app(tmp_path)
    for index in range(120):
        app.archive.add_entry(ArchiveEntry(
            url=f"https://example.com/{index}",
            file_path=str(tmp_path / f"{index}.jpg"),
            file_name=f"file-{index}.jpg", backend="gallery-dl",
            file_size=1000 + index, source_site="example",
            media_type=MediaType.IMAGE,
        ))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-archive")
        await app._refresh_archive()
        await pilot.pause()
        table = app.query_one("#archive-table", DataTable)
        assert app._archive_limit == 50
        assert table.row_count == 50
        assert app._archive_has_more

        await app._load_more_archive()
        await pilot.pause()
        assert app._archive_limit == 100
        assert table.row_count == 100
        assert app._archive_has_more

        await app._load_more_archive()
        await pilot.pause()
        assert app._archive_limit == 150
        assert table.row_count == 120
        assert not app._archive_has_more


@pytest.mark.asyncio
async def test_archive_loads_more_when_scrolled_to_the_bottom(tmp_path):
    app, _queue = make_app(tmp_path)
    for index in range(60):
        app.archive.add_entry(ArchiveEntry(
            url=f"https://example.com/s{index}",
            file_path=str(tmp_path / f"s{index}.jpg"),
            file_name=f"scrolled-{index}.jpg", backend="gallery-dl",
            file_size=1000, source_site="example", media_type=MediaType.IMAGE,
        ))
    async with app.run_test(size=(120, 24)) as pilot:
        await pilot.pause()
        app.action_activate("tab-archive")
        await asyncio.sleep(0.7)
        table = app.query_one("#archive-table", DataTable)
        assert table.row_count == 50
        table.scroll_to(y=table.virtual_size.height, animate=False)
        await pilot.pause()
        await app._tick()
        await pilot.pause()
        assert app._archive_limit == 100
        assert table.row_count == 60


@pytest.mark.asyncio
async def test_engine_settings_modal_and_concurrency_save(tmp_path, monkeypatch):
    from tui.app import EngineConfigModal, EngineSettingsModal

    opened = []
    monkeypatch.setattr("tui.app._open_in_editor", lambda path: opened.append(path))
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        app.action_engine_settings()
        await pilot.pause()
        assert isinstance(app.screen, EngineSettingsModal)
        assert len(app.screen.query_one(OptionList).options) == 6

        app._engine_settings_result("yt-dlp")
        await pilot.pause()
        assert isinstance(app.screen, EngineConfigModal)
        limit = app.screen.query_one("#engine-limit", Input)
        assert limit.value == str(app.config.get_engine_limit("yt-dlp"))
        preview = str(app.screen.query_one("#engine-preview", Static).content)
        assert "--merge-output-format" in preview
        assert "hunter2" not in preview

        await pilot.click("#engine-open")
        assert opened and opened[0].name == "yt-dlp.conf"

        limit.value = "4"
        await pilot.click("#engine-save")
        assert await _wait_until(lambda: app.config.get_engine_limit("yt-dlp") == 4)


@pytest.mark.asyncio
async def test_stdout_and_warnings_are_captured_into_the_log(tmp_path):
    import sys
    import warnings

    original_stdout = sys.stdout
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        print("captured-stdout-line")
        warnings.warn("captured-warning-line", UserWarning)
        await pilot.pause()
        messages = [message for _level, message in app._log_handler.records]
        assert any("captured-stdout-line" in message for message in messages)
        assert any("captured-warning-line" in message for message in messages)
        assert sys.stdout is not original_stdout
    assert sys.stdout is original_stdout


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows terminal-window path")
async def test_auth_button_spawns_a_terminal_window(tmp_path, monkeypatch):
    calls = []

    class FakeProcess:
        def wait(self):
            return 0

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeProcess()

    monkeypatch.setattr("tui.app.subprocess.Popen", fake_popen)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        auth_button = app.query_one("#btn-auth", Button)
        auth_button.scroll_visible(animate=False)
        await pilot.pause()
        await pilot.click(auth_button)
        await pilot.pause()
    assert calls
    command, kwargs = calls[0]
    assert command[-1] == "auth"
    assert Path(command[1]).name == "multi-dl.py"
    assert kwargs.get("cwd")
    if sys.platform == "win32":
        assert kwargs.get("creationflags")


@pytest.mark.asyncio
async def test_auth_falls_back_to_a_suspended_terminal(tmp_path, monkeypatch):
    import contextlib

    calls = []
    monkeypatch.setattr(MultiDlTui, "_spawn_auth_window", lambda self: None)
    monkeypatch.setattr(MultiDlTui, "suspend", lambda self: contextlib.nullcontext())
    monkeypatch.setattr(
        "tui.app.subprocess.call",
        lambda command, cwd=None: calls.append((command, cwd)) or 0)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        auth_button = app.query_one("#btn-auth", Button)
        auth_button.scroll_visible(animate=False)
        await pilot.pause()
        await pilot.click(auth_button)
        await pilot.pause()
    assert calls
    command, cwd = calls[0]
    assert command[-1] == "auth"
    assert Path(command[1]).name == "multi-dl.py"
    assert cwd


@pytest.mark.asyncio
async def test_watch_toggle_is_compact_and_has_hover_and_press_states(tmp_path):
    from textual.color import Color

    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        button = app.query_one("#btn-watch", Button)
        assert button.label.plain == "○ watch"
        assert button.region.height == 1

        app._watch_on = True
        app._update_watch_button()
        await pilot.pause()
        assert button.label.plain == "● watch"
        assert button.has_class("on")

        button.add_class("-active")
        await pilot.pause()
        assert button.styles.background == Color.parse("#34d399")

        button.remove_class("-active")
        await pilot.hover("#btn-watch")
        await pilot.pause()
        assert button.styles.background == Color.parse("#1b2b25")


@pytest.mark.asyncio
async def test_watch_button_toggles_and_watch_urls_start_downloads(tmp_path, monkeypatch):
    class FakeWatch:
        def __init__(self):
            self.running = False

        async def start(self):
            self.running = True
            return True

        async def stop(self):
            self.running = False

        async def shutdown(self):
            self.running = False

    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        watch = FakeWatch()
        app._watch = watch
        button = app.query_one("#btn-watch", Button)

        app.on_button_pressed(Button.Pressed(button))
        assert await _wait_until(lambda: app._watch_on and watch.running)
        assert button.label.plain == "● watch"

        app.on_button_pressed(Button.Pressed(button))
        assert await _wait_until(lambda: not app._watch_on and not watch.running)
        assert button.label.plain == "○ watch"

        calls = []

        async def fake_ingest(urls, *, start_now):
            calls.append((urls, start_now))

        monkeypatch.setattr(app, "_ingest", fake_ingest)
        app._on_watch_urls(["https://example.com/watch.jpg"])
        await asyncio.sleep(0)
        assert calls == [(["https://example.com/watch.jpg"], True)]


@pytest.mark.asyncio
async def test_successive_notifications_replace_in_the_same_place(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.notify("first")
        await pilot.pause()
        await asyncio.sleep(0.4)
        racks = list(app.screen.query("#textual-toastrack"))
        assert racks
        rack = racks[0]
        first = list(rack.query("Toast"))
        assert len(first) == 1
        first_y = first[0].region.y

        app.notify("second")
        await pilot.pause()
        await asyncio.sleep(0.4)
        toasts = list(rack.query("Toast"))
        assert len(toasts) == 1
        assert toasts[0].region.y == first_y
        assert len(rack.children) == 1


@pytest.mark.asyncio
async def test_quit_button_at_the_end_of_the_tab_bar_exits(tmp_path, monkeypatch):
    from textual.color import Color

    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        button = app.query_one("#btn-quit", Button)
        assert button.label.plain == "Quit"
        assert button.region.height == 3
        tabs = app.query_one(Tabs)
        assert button.region.x >= tabs.region.right

        await pilot.hover("#btn-quit")
        await pilot.pause()
        assert button.styles.background == Color.parse("#3a1f24")

        button.add_class("-active")
        await pilot.pause()
        assert button.styles.background == Color.parse("#f87171")
        button.remove_class("-active")

        exited = []
        monkeypatch.setattr(app, "exit", lambda: exited.append(True))
        app.on_button_pressed(Button.Pressed(button))
        assert exited


@pytest.mark.asyncio
async def test_table_engine_cells_use_engine_colours(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://i.redd.it/example.jpeg")
    failed = queue.add("https://youtu.be/example")
    queue.mark_status(failed.id, TaskStatus.FAILED, error="nope")
    app.archive.add_entry(ArchiveEntry(
        url="https://i.redd.it/example.jpeg", file_path=str(tmp_path / "a.jpg"),
        file_name="a.jpg", backend="gallery-dl", file_size=1,
        source_site="reddit", media_type=MediaType.IMAGE,
    ))
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-queue")
        await pilot.pause()
        await app._refresh_queue()
        queue_table = app.query_one("#queue-table", DataTable)
        assert "#fbbf24" in str(queue_table.get_cell_at(Coordinate(0, 1)).style)

        app.action_activate("tab-failed")
        await pilot.pause()
        await app._refresh_failed()
        failed_table = app.query_one("#failed-table", DataTable)
        assert "#f87171" in str(failed_table.get_cell_at(Coordinate(0, 1)).style)

        app.action_activate("tab-archive")
        await pilot.pause()
        await app._refresh_archive()
        archive_table = app.query_one("#archive-table", DataTable)
        assert "#fbbf24" in str(archive_table.get_cell_at(Coordinate(0, 1)).style)


@pytest.mark.asyncio
async def test_settings_concurrency_and_min_free_share_row(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        for left_id, right_id in (
            ("#set-concurrency", "#set-min-free"),
            ("#set-notify", "#set-notify-timeout"),
            ("#btn-engine-settings", "#btn-engine-update"),
        ):
            left = app.query_one(left_id).region
            right = app.query_one(right_id).region
            assert left.y < right.bottom and right.y < left.bottom
            assert left.right <= right.x


@pytest.mark.asyncio
async def test_settings_sticky_footer_dirty_revert_and_save(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        scroll = app.query_one(".settings-scroll").region
        footer = app.query_one(".settings-footer").region
        assert footer.y >= scroll.bottom

        dirty = app.query_one("#settings-dirty", Static)
        save = app.query_one("#btn-save", Button)
        revert = app.query_one("#btn-settings-revert", Button)
        concurrency = app.query_one("#set-concurrency", Input)
        assert str(dirty.content) == ""
        assert save.disabled is True
        assert revert.disabled is True

        concurrency.value = "5"
        await pilot.pause()
        assert "Unsaved" in str(dirty.content)
        assert save.disabled is False
        assert revert.disabled is False

        await pilot.click(revert)
        await pilot.pause()
        assert concurrency.value == "3"
        assert str(dirty.content) == ""
        assert save.disabled is True

        concurrency.value = "5"
        await pilot.pause()
        await pilot.click(save)
        assert await _wait_until(lambda: app.config.get("general", "concurrent_downloads") == 5)
        assert await _wait_until(lambda: str(dirty.content) == "")
        assert save.disabled is True


@pytest.mark.asyncio
async def test_settings_update_button_runs_updater_without_blocking_ui(
        tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    instances = []

    class FakeUpdater:
        def __init__(self, config):
            self.config = config
            instances.append(self)

        def update_all(self, on_progress=None):
            started.set()
            if on_progress:
                on_progress("yt-dlp", "Updating: yt-dlp · checking… (1/2)")
            assert release.wait(5)
            return {"yt-dlp": True, "gallery-dl": True}

    monkeypatch.setattr("tui.app.EngineUpdater", FakeUpdater)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        button = app.query_one("#btn-engine-update", Button)
        assert button.label.plain == "Update engines"
        button.scroll_visible(animate=False)
        await pilot.pause()
        await pilot.click(button)
        assert await _wait_until(started.is_set)
        await pilot.pause()
        assert app._engine_update_running is True
        assert button.disabled is True
        assert button.label.plain == "Updating…"
        assert instances[0].config is app.config
        assert await _wait_until(
            lambda: "Updating: yt-dlp · checking… (1/2)" in app._engine_update_status)
        status_text = str(app.query_one("#status-left", Static).render())
        assert "Updating: yt-dlp · checking… (1/2)" in status_text
        assert "Idle" not in status_text

        # A second request while running is ignored and the UI still responds.
        app.action_update_engines()
        await app._tick()
        await pilot.pause()
        assert len(instances) == 1

        release.set()
        assert await _wait_until(lambda: not app._engine_update_running)
        await pilot.pause()
        assert button.disabled is False
        assert button.label.plain == "Update engines"
        assert app._engine_update_status == ""
        message = next(iter(app._notifications)).message
        assert "all 2 engines OK" in message


@pytest.mark.asyncio
async def test_engine_update_reports_failed_engines(tmp_path, monkeypatch):
    class FakeUpdater:
        def __init__(self, config):
            pass

        def update_all(self, on_progress=None):
            return {"yt-dlp": True, "gallery-dl": False, "terabox-dl": False}

    monkeypatch.setattr("tui.app.EngineUpdater", FakeUpdater)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.action_update_engines()
        assert await _wait_until(lambda: not app._engine_update_running)
        await pilot.pause()
        button = app.query_one("#btn-engine-update", Button)
        assert button.disabled is False
        assert button.label.plain == "Update engines"
        message = next(iter(app._notifications)).message
        assert "1/3 engines OK" in message
        assert "gallery-dl" in message
        assert "terabox-dl" in message


@pytest.mark.asyncio
async def test_engine_update_error_restores_button_and_notifies(
        tmp_path, monkeypatch):
    class ExplodingUpdater:
        def __init__(self, config):
            pass

        def update_all(self, on_progress=None):
            raise RuntimeError("network down")

    monkeypatch.setattr("tui.app.EngineUpdater", ExplodingUpdater)
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.action_update_engines()
        assert await _wait_until(lambda: not app._engine_update_running)
        await pilot.pause()
        button = app.query_one("#btn-engine-update", Button)
        assert button.disabled is False
        assert button.label.plain == "Update engines"
        message = next(iter(app._notifications)).message
        assert "Engine update failed: network down" in message


@pytest.mark.asyncio
async def test_dynamic_status_bar_formatting(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)):
        assert str(app._format_status_bar(0, 0, 0, 0)) == "Idle"
        assert str(app._format_status_bar(0, 1, 5, 0)) == "Idle  ·  1 Queue  ·  5 Failed"
        assert str(app._format_status_bar(0, 1, 0, 0)) == "Idle  ·  1 Queue"
        assert str(app._format_status_bar(0, 0, 5, 0)) == "Idle  ·  5 Failed"
        active = str(app._format_status_bar(3, 5, 2, 2_100_000))
        assert active.startswith("3 Downloading  ·  5 Queue  ·  2 Failed  ·  ")
        assert "/s" in active
        no_fail = str(app._format_status_bar(2, 0, 0, 1024))
        assert "2 Downloading" in no_fail
        assert "Queue" not in no_fail
        assert "Failed" not in no_fail
        app._engine_update_running = True
        app._engine_update_status = "Updating: yt-dlp · checking… (2/7)"
        updating = str(app._format_status_bar(0, 0, 0, 0))
        assert updating == "Updating: yt-dlp · checking… (2/7)"
        assert "Idle" not in updating


@pytest.mark.asyncio
async def test_engine_update_and_downloads_are_mutually_exclusive(tmp_path, monkeypatch):
    calls = []

    class FakeUpdater:
        def __init__(self, config):
            pass

        def update_all(self, on_progress=None):
            calls.append("update")
            return {}

    monkeypatch.setattr("tui.app.EngineUpdater", FakeUpdater)
    app, queue = make_app(tmp_path, run_dispatcher=False)
    app.run_dispatcher = True
    queue.add("https://example.com/a.jpg")
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        # Block engine update while a download slot is active.
        sid = app.tracker.assign_slot("vid", "yt-dlp", "https://youtu.be/x")
        app.tracker.update_slot(sid, percent=10.0, phase="downloading")
        app.action_update_engines()
        await pilot.pause()
        assert app._engine_update_running is False
        assert calls == []
        assert any("active" in n.message for n in app._notifications)

        # Block starting downloads while an engine update is running.
        app.tracker.finish_slot(sid)
        app._engine_update_running = True
        await app._ensure_runner()
        await pilot.pause()
        assert app._runner is None
        assert any("updating" in n.message for n in app._notifications)


@pytest.mark.asyncio
async def test_engine_update_is_skipped_in_demo_mode(monkeypatch):
    calls = []

    class FakeUpdater:
        def __init__(self, config):
            calls.append(config)

        def update_all(self, on_progress=None):
            calls.append("run")
            return {}

    monkeypatch.setattr("tui.app.EngineUpdater", FakeUpdater)
    app = MultiDlTui(demo=True)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.action_update_engines()
        await pilot.pause()
        assert app._engine_update_running is False
        message = next(iter(app._notifications)).message
        assert "demo mode" in message
    assert calls == []


@pytest.mark.asyncio
async def test_concurrent_ensure_runner_starts_only_one_batch(tmp_path, monkeypatch):
    app, queue = make_app(tmp_path, run_dispatcher=False)
    app.run_dispatcher = True
    queue.add("https://example.com/a.jpg")
    started = []
    release = asyncio.Event()

    async def fake_run(*, quiet=True, tracker=None):
        started.append(1)
        await release.wait()

    monkeypatch.setattr(app.dispatcher, "run", fake_run)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        await asyncio.gather(
            app._ensure_runner(), app._ensure_runner(), app._ensure_runner())
        await asyncio.sleep(0.05)
        await pilot.pause()
        assert len(started) == 1
        assert app._runner is not None
        release.set()


@pytest.mark.asyncio
async def test_finished_batch_reports_skipped_duplicates(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()

        async def fake_run():
            return BatchSummaryReport(total_items=1, skipped_count=1)

        app._runner = asyncio.create_task(fake_run())
        await asyncio.sleep(0.05)
        await app._tick()
        await pilot.pause()
        assert app._runner is None
        assert len(app._notifications) == 1
        message = next(iter(app._notifications)).message
        assert "skipped" in message.lower()
        assert "Force re-download" in message


@pytest.mark.asyncio
async def test_tick_ignores_a_missing_status_bar(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.query_one("#status-left", Static).remove()
        await pilot.pause()
        await app._tick()


def test_priority_cell_lights_the_pressed_arrow(tmp_path):
    app, _queue = make_app(tmp_path)
    idle = app._priority_cell(10, "item-1")
    assert "on #c4b5fd" not in str(idle.spans[0].style)
    app._priority_flash = ("item-1", True)
    top = app._priority_cell(10, "item-1")
    assert "on #c4b5fd" in str(top.spans[0].style)
    app._priority_flash = ("item-1", False)
    bottom = app._priority_cell(10, "item-1")
    assert "on #c4b5fd" in str(bottom.spans[2].style)


@pytest.mark.asyncio
async def test_priority_click_flashes_the_pressed_arrow(tmp_path):
    app, queue = make_app(tmp_path)
    queue.add("https://example.com/a.jpg")
    target = queue.add("https://example.com/b.jpg")
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        app.action_activate("tab-queue")
        await pilot.pause()
        await app._refresh_queue()
        table = app.query_one("#queue-table", QueueTable)
        region = table._get_cell_region(Coordinate(1, 5))
        await pilot.click("#queue-table", offset=(region.x + 1, region.y))
        assert await _wait_until(lambda: app._priority_flash is not None)
        assert app._priority_flash == (target.id, True)
        assert await _wait_until(lambda: app._priority_flash is None)


@pytest.mark.asyncio
async def test_notification_duration_setting_controls_toast_timeout(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 32), notifications=True) as pilot:
        await pilot.pause()
        app.action_activate("tab-settings")
        await pilot.pause()
        duration = app.query_one("#set-notify-timeout", Input)
        duration.value = "2"
        await pilot.pause()
        save = app.query_one("#btn-save", Button)
        assert save.disabled is False
        await pilot.click(save)
        assert await _wait_until(
            lambda: app.config.get("general", "notification_timeout") == 2)
        await pilot.pause()
        app.notify("hello")
        await pilot.pause()
        note = next(iter(app._notifications))
        assert note.timeout == 2.0


@pytest.mark.asyncio
async def test_download_card_footer_left_aligns_count_file_and_status(tmp_path):
    app, _queue = make_app(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.action_activate("tab-downloads")
        await pilot.pause()
        sid = app.tracker.assign_slot("left", "gallery-dl", "https://x.com/i/status/1")
        app.tracker.update_slot(
            sid, percent=0.0, file_name="photo.jpg",
            status_message="Fetching metadata", file_index=2, total_files=9,
            phase="resolving",
        )
        await app._refresh_downloads()
        await pilot.pause()
        card = app.query_one(".download-card")
        count = card.query_one(".dl-count", Static)
        file_widget = card.query_one(".dl-file", Static)
        status = card.query_one(".dl-status", Static)
        assert count.region.x <= file_widget.region.x <= status.region.x
        assert count.region.right <= file_widget.region.x
        assert status.region.x - count.region.x < 40
        assert "Fetching metadata" in str(status.content)
