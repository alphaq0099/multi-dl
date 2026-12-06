"""Generate preview screenshots of the real TUI with seeded demo state."""

import asyncio
import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.archive import ArchiveManager  # noqa: E402
from core.config import ConfigManager  # noqa: E402
from core.models import ArchiveEntry, MediaType, TaskStatus  # noqa: E402
from core.queue_manager import QueueManager  # noqa: E402
from tui.app import FilterOptions, MultiDlTui  # noqa: E402

OUT = ROOT / "docs" / "preview"


async def seed_and_shoot() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tui-preview-"))
    config = ConfigManager(tmp / "config.json")
    queue = QueueManager(tmp / "queue.json")
    archive = ArchiveManager(tmp / "archive.db")

    queue.add_batch([
        "https://www.reddit.com/r/pics/comments/abc/title/",
        "https://www.reddit.com/media?url=https%3A%2F%2Fi.redd.it%2Fcbzbq2droj4i1.jpeg",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://knowyourmeme.com/photos/123",
    ])
    items = queue.list_all()
    if items:
        queue.mark_status(items[0].id, TaskStatus.FAILED, error="HTTP 403 — cookies required")

    sample = tmp / "sample.jpg"
    sample.write_bytes(b"x" * 92_000)
    archive.add_entry(ArchiveEntry(
        url="https://i.redd.it/cbzbq2droj4i1.jpeg", file_path=str(sample),
        file_name="cbzbq2droj4i1.jpg", backend="gallery-dl", file_size=92_000,
        source_site="reddit", media_type=MediaType.IMAGE,
    ))

    app = MultiDlTui(config=config, queue_manager=queue, archive=archive,
                     run_dispatcher=False)
    app._runner_state = "Running"
    async with app.run_test(size=(140, 38)) as pilot:
        await pilot.pause()
        for index, (title, file_name, engine, percent, url) in enumerate((
            ("Reddit r/pics — cbzbq2droj4i1", "cbzbq2droj4i1.jpg", "gallery-dl", 82.0,
             "https://www.reddit.com/r/pics/comments/abc/"),
            ("Lo-fi beats mix — 1 hour", "lo-fi_beats_mix_01.mp4", "yt-dlp", 51.0,
             "https://youtu.be/eMys566gEbg"),
        )):
            sid = app.tracker.assign_slot(f"demo-{index}", engine, url)
            app.tracker.update_slot(
                sid, percent=percent, downloaded=int(percent * 1_120_000),
                total=112_000_000, speed=1_200_000, title=title, file_name=file_name,
                phase="downloading", status_message="Downloading",
                file_index=index + 1, total_files=2,
            )
        await app._refresh_downloads()
        await app._refresh_status()

        app.query_one("#link-input").text = (
            "https://www.reddit.com/media?url=https%3A%2F%2Fi.redd.it%2Fcbzbq2droj4i1.jpeg\n"
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        )
        logging.getLogger("multi.tui").warning("cyberdrop-dl not installed — failover to gallery-dl")

        for tab_id, name in (
            ("tab-add", "add-links"),
            ("tab-queue", "queue"),
            ("tab-downloads", "downloads"),
            ("tab-failed", "failed"),
            ("tab-archive", "archive"),
            ("tab-settings", "settings"),
        ):
            app.action_activate(tab_id)
            await pilot.pause()
            if tab_id == "tab-archive":
                await app._refresh_archive()
                await pilot.pause()
            result = app.save_screenshot(f"{name}.svg", path=str(OUT))
            if hasattr(result, "__await__"):
                await result

        app.action_show_logs()
        await pilot.pause()
        result = app.save_screenshot("logs.svg", path=str(OUT))
        if hasattr(result, "__await__"):
            await result
        app.pop_screen()
        await pilot.pause()

        app.push_screen(FilterOptions(["https://i.redd.it/cbzbq2droj4i1.jpeg"]))
        await pilot.pause()
        result = app.save_screenshot("filter.svg", path=str(OUT))
        if hasattr(result, "__await__"):
            await result
        app.pop_screen()
    print("saved previews to", OUT)


if __name__ == "__main__":
    asyncio.run(seed_and_shoot())
