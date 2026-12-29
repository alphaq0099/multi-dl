"""MULTI_DOWNLOADER terminal UI (Textual).

Design language: dark, low-contrast surfaces, one purple accent, floating labels,
borderless tables, coloured key hints. Layout follows the project wireframes:
Add Links · Downloads · Queue · Failed · Archived · Settings.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from rich.markup import escape
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.color import Color
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.coordinate import Coordinate
from textual.css.query import NoMatches
from textual.message import Message
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets.option_list import Option
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Input,
    Label,
    OptionList,
    ProgressBar,
    RichLog,
    Static,
    Tab,
    Tabs,
    TextArea,
)

from core.archive import ArchiveManager
from core.clipboard import (
    ClipboardWatcher,
    ClipboardWatcherController,
    extract_urls,
    get_clipboard_text,
)
from core.config import ConfigManager
from core.config_preview import mask_config_text
from core.dispatcher import QueueDispatcher
from core.error_text import error_reason
from core.files import safe_name
from core.terminal import Style, truncate_to_width
from core.formatting import format_bytes
from core.gui_tracker import GuiDownloadSlot, GuiMultiBarTracker
from core.models import QueueItem, TaskStatus
from core.queue_manager import QueueManager
from core.router import URLRouter
from core.saved_links import append_save, list_saves, read_save
from core.updater import EngineUpdater
from core.url_guard import check_url
from core.url_unwrap import unwrap_media_url
from core.workers import run_blocking

TUI_THEME = Theme(
    name="multi",
    primary="#a78bfa",
    secondary="#8b5cf6",
    accent="#c4b5fd",
    success="#34d399",
    warning="#fbbf24",
    error="#f87171",
    foreground="#d7d7e0",
    background="#141418",
    surface="#1b1b22",
    panel="#1d1a2b",
)

ARCHIVE_PAGE_SIZE = 50

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENGINE_ORDER = ("yt-dlp", "gallery-dl", "telegram-dl", "terabox-dl",
                "cyberdrop-dl", "anypic-dl")
FALLBACK_CONFIG_FILES = {
    "yt-dlp": "configs/yt-dlp.conf",
    "gallery-dl": "configs/gallery-dl.json",
    "telegram-dl": "configs/telegram-dl.json",
    "terabox-dl": "configs/terabox-dl.json",
    "cyberdrop-dl": "configs/cyberdrop-dl.json",
    "anypic-dl": "configs/anypic-dl.json",
}


def _open_in_editor(path: Path) -> None:
    """Open a config file in the OS default app."""
    target = str(path)
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])

MUTED = "#8b8b99"
DIM = "#6f6f7d"

def _engine_color(name: Optional[str]) -> str:
    """The CLI's engine palette as hex (single source of truth: core.terminal)."""
    return Style.engine_hex_color(name)

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tiff"}
_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v"}
_VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "twitter.com", "x.com")


def _classify_links(links: List[str]) -> set[str]:
    kinds: set[str] = set()
    for raw in links:
        url = unwrap_media_url(raw)
        parsed = urlparse(url)
        ext = Path(parsed.path).suffix.lower()
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if ext in _VIDEO_EXTS or any(host == h or host.endswith("." + h) for h in _VIDEO_HOSTS):
            kinds.add("video")
        elif ext in _IMAGE_EXTS:
            kinds.add("image")
        else:
            kinds.add("unknown")
    return kinds


class QueueLogHandler(logging.Handler):
    """Collects log records for the Logs modal (CPython deque append is atomic)."""

    def __init__(self, maxlen: int = 500) -> None:
        super().__init__()
        self.records: deque[tuple[int, str]] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            message = record.getMessage()
        self.records.append((record.levelno, message))


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class _TuiLogStream(io.TextIOBase):
    """Redirect print/warnings to the in-app log instead of the screen."""

    encoding = "utf-8"
    errors = "replace"

    def __init__(self, name: str) -> None:
        super().__init__()
        self._logger = logging.getLogger(f"tui.{name}")
        self._buffer = ""
        self._lock = threading.Lock()

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if not text:
            return 0
        cleaned = _ANSI_RE.sub("", str(text)).replace("\r", "\n")
        with self._lock:
            self._buffer += cleaned
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                self._emit(line)
            if len(self._buffer) > 2000:
                self._emit(self._buffer)
                self._buffer = ""
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._buffer:
                self._emit(self._buffer)
                self._buffer = ""

    def _emit(self, line: str) -> None:
        line = line.rstrip()
        if line:
            self._logger.info(line)


class LinkInput(TextArea):
    """Link box where Enter submits and Ctrl+J / Shift+Enter inserts a newline."""

    class Submitted(Message):
        """Posted when the user presses Enter in the link box."""

    async def _on_key(self, event: events.Key) -> None:
        if event.key in ("ctrl+v", "ctrl+shift+v"):
            text = get_clipboard_text()
            if text:
                self.insert(text)
            event.stop()
            event.prevent_default()
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted())
            return
        # Ctrl+J is the only newline chord Windows terminals report distinctly
        # (Shift+Enter arrives as plain Enter in Textual's win32 driver).
        if event.key in ("shift+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)

    async def _on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3:
            text = get_clipboard_text()
            if text:
                if not text.endswith(("\n", "\r")):
                    text += "\n"
                result = self.insert(text, maintain_selection_offset=False)
                self.move_cursor(result.end_location)
            self.focus()
            event.stop()
            event.prevent_default()
            return
        await super()._on_mouse_down(event)


class QueueTable(DataTable):
    """Queue table; the Priority cell's halves move an item top or bottom."""

    class PriorityClicked(Message):
        """Left half of the Priority cell = top, right half = bottom."""

        def __init__(self, item_id: str, *, to_top: bool) -> None:
            self.item_id = item_id
            self.to_top = to_top
            super().__init__()

    async def _on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        row_index = meta.get("row", -1)
        column_index = meta.get("column", -1)
        if row_index >= 0 and column_index >= 0:
            try:
                row_key, column_key = self.coordinate_to_cell_key(
                    Coordinate(row_index, column_index))
            except Exception:
                row_key = column_key = None
            if column_key is not None and column_key.value == "priority":
                region = self._get_cell_region(Coordinate(row_index, column_index))
                click_x = event.x + self.scroll_offset.x
                to_top = click_x < region.x + region.width / 2
                self.post_message(self.PriorityClicked(
                    str(row_key.value or ""), to_top=to_top))
                event.stop()
                return
        await super()._on_click(event)


class FilterOptions(ModalScreen[Optional[Dict[str, Any]]]):
    """Link-aware filters for the next Add / Jump Queue."""

    def __init__(self, links: List[str]) -> None:
        super().__init__()
        self.links = links
        self.kinds = _classify_links(links)

    BINDINGS = [("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        kinds = self.kinds or {"unknown"}
        has_video = bool(kinds & {"video", "unknown"})
        has_image = bool(kinds & {"image", "unknown"})
        detected = ", ".join(sorted(kinds)) if self.links else "no links"
        with Container(id="adv-box"):
            yield Static("Filter options", classes="modal-title")
            yield Static(f"Detected: {detected}  ·  {len(self.links)} link(s)", classes="hint")
            audio = Checkbox("Audio only", id="opt-audio", compact=True)
            audio.disabled = not has_video
            yield audio
            video = Checkbox("Video only", id="opt-video", compact=True)
            video.disabled = not has_video
            yield video
            images = Checkbox("Images only", id="opt-images", compact=True)
            images.disabled = not has_image
            yield images
            yield Checkbox("Force re-download", id="opt-force", compact=True)
            yield Checkbox("Skip archive (no-archive)", id="opt-no-archive", compact=True)
            with Horizontal(classes="adv-row"):
                yield Label("Max resolution")
                resolution = Input(placeholder="best / 1080p / 720p", id="opt-resolution")
                resolution.disabled = not has_video
                yield resolution
            yield Static("Filters apply to the next Add to Queue / Jump Queue.", classes="hint")
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="adv-cancel")
                yield Button("Apply filters", id="adv-save", variant="primary")

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "adv-cancel":
            self.dismiss(None)
            return
        if event.button.id != "adv-save":
            return
        options: Dict[str, Any] = {}
        if self.query_one("#opt-audio", Checkbox).value:
            options["extract_audio"] = True
            options["audio_only"] = True
        if self.query_one("#opt-video", Checkbox).value:
            options["video_only"] = True
        if self.query_one("#opt-images", Checkbox).value:
            options["images_only"] = True
        if self.query_one("#opt-force", Checkbox).value:
            options["force"] = True
        if self.query_one("#opt-no-archive", Checkbox).value:
            options["no_archive"] = True
        resolution = self.query_one("#opt-resolution", Input).value.strip()
        if resolution:
            options["resolution"] = resolution
        self.dismiss(options)


class SaveLinksModal(ModalScreen[Optional[str]]):
    """Choose or create a named link list to append the pasted links to."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, urls: List[str]) -> None:
        super().__init__()
        self.urls = urls
        self._saves = list_saves()

    def compose(self) -> ComposeResult:
        with Container(id="save-box"):
            yield Static("Save links for later", classes="modal-title")
            yield Static(
                f"{len(self.urls)} link(s) — existing files append and de-duplicate.",
                classes="hint")
            if self._saves:
                yield OptionList(
                    *[Option(f"{save.name}  ({save.count})", id=save.name)
                      for save in self._saves],
                    id="save-list")
            else:
                yield Static("No saved files yet — type a new name.", classes="hint")
            yield Input(placeholder="file name (new or existing)", id="save-name")
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="save-cancel")
                yield Button("Save", id="save-ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#save-name", Input).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        field = self.query_one("#save-name", Input)
        field.value = str(event.option.id or "")
        field.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in (
                "set-download-dir", "set-concurrency", "set-min-free", "set-proxy"):
            self._update_settings_dirty()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id in ("set-private", "set-notify"):
            self._update_settings_dirty()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-ok":
            self._submit()
        else:
            self.dismiss(None)

    def _submit(self) -> None:
        name = self.query_one("#save-name", Input).value.strip()
        if not name:
            self.app.notify("Enter a file name.", severity="warning")
            return
        self.dismiss(name)

    def action_cancel(self) -> None:
        self.dismiss(None)


class LoadSaveModal(ModalScreen[Optional[str]]):
    """Pick a saved link list to enqueue and start."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self) -> None:
        super().__init__()
        self._saves = list_saves()

    def compose(self) -> ComposeResult:
        with Container(id="load-box"):
            yield Static("Load saved links", classes="modal-title")
            if self._saves:
                yield Static("Links are queued at normal priority and started.",
                             classes="hint")
                yield OptionList(
                    *[Option(f"{save.name}  ({save.count})", id=save.name)
                      for save in self._saves],
                    id="load-list")
            else:
                yield Static("No saved files yet — use Save For Later first.",
                             classes="hint")
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="load-cancel")
                yield Button("Load & Download", id="load-ok", variant="primary")

    def on_mount(self) -> None:
        lists = self.query(OptionList)
        if lists:
            lists.first(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(str(event.option.id or ""))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "load-ok":
            options = self.query(OptionList)
            if not options:
                self.app.notify("No saved files to load.", severity="warning")
                return
            option = options.first(OptionList).highlighted_option
            if option is None:
                self.app.notify("Choose a saved file first.", severity="warning")
                return
            self.dismiss(str(option.id or ""))
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class FailureDetailsModal(ModalScreen[None]):
    """Full failure reason for one failed queue item."""

    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, item: QueueItem) -> None:
        super().__init__()
        self.item = item

    def compose(self) -> ComposeResult:
        try:
            host = URLRouter.get_host_identifier(self.item.url, self.item.backend or "")
        except Exception:
            host = (urlparse(self.item.url).hostname or "").lower()
        added_at = self.item.added_at
        added = (added_at.strftime("%Y-%m-%d %H:%M")
                 if hasattr(added_at, "strftime") else str(added_at))
        raw_error = self.item.error_message or ""
        reason = error_reason(raw_error)
        with Container(id="details-box"):
            yield Static("Failure details", classes="modal-title")
            yield Static(f"[bold {TUI_THEME.accent}]Link[/]  {escape(self.item.url)}",
                         classes="detail-line")
            yield Static(f"[bold {TUI_THEME.accent}]Engine[/]  "
                         f"{escape(self.item.backend or 'auto')}", classes="detail-line")
            yield Static(f"[bold {TUI_THEME.accent}]Host[/]  {escape(host)}",
                         classes="detail-line")
            yield Static(f"[bold {TUI_THEME.accent}]Added[/]  {escape(added)}",
                         classes="detail-line")
            with VerticalScroll(id="details-scroll"):
                yield Static(f"[bold {TUI_THEME.accent}]Reason[/]", classes="detail-line")
                yield Static(f"[red]{escape(reason)}[/]", id="details-reason")
                if raw_error.strip() and raw_error.strip() != reason:
                    yield Static(f"[bold {TUI_THEME.accent}]Full output[/]",
                                 classes="detail-line")
                    yield Static(f"[dim]{escape(raw_error)}[/]", id="details-full")
            with Horizontal(classes="actions"):
                yield Button("Close", id="details-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class EngineSettingsModal(ModalScreen[Optional[str]]):
    """Pick an engine to inspect or edit its native config."""

    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, engines: List[Tuple[str, int, Path]]) -> None:
        super().__init__()
        self.engines = engines

    def compose(self) -> ComposeResult:
        with Container(id="engine-list-box"):
            yield Static("Engine settings", classes="modal-title")
            yield Static(
                "Max concurrent = simultaneous downloads for that engine. "
                "Native configs open in your default editor.",
                classes="hint")
            yield OptionList(
                *[Option(f"{engine:<14} {limit:>2}   {path.name}", id=engine)
                  for engine, limit, path in self.engines],
                id="engine-list")
            with Horizontal(classes="actions"):
                yield Button("Close", id="engine-list-close")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(str(event.option.id or ""))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class EngineConfigModal(ModalScreen[Optional[Tuple[str, int]]]):
    """Per-engine concurrency and a masked preview of the native config."""

    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, engine: str, path: Path, concurrency: int) -> None:
        super().__init__()
        self.engine = engine
        self.path = Path(path)
        self.concurrency = concurrency

    def _example_path(self) -> Path:
        return self.path.with_name(f"{self.path.stem}.example{self.path.suffix}")

    def compose(self) -> ComposeResult:
        exists = self.path.exists()
        example = self._example_path()
        open_button = Button("Open in editor", id="engine-open")
        open_button.disabled = not exists
        with Container(id="engine-box"):
            yield Static(f"{self.engine} settings", classes="modal-title")
            yield Static(f"Config file: {self.path}", id="engine-path",
                         classes="hint")
            yield Static("exists" if exists else "missing", id="engine-file-state",
                         classes="hint")
            with Horizontal(classes="settings-row"):
                yield Label("Max concurrent")
                yield Input(str(self.concurrency), id="engine-limit")
            yield Static("Preview — obvious credentials are masked.", classes="hint")
            with VerticalScroll(id="engine-preview-scroll"):
                yield Static(Text(mask_config_text(self.path)), id="engine-preview")
            with Horizontal(classes="actions"):
                if not exists and example.exists():
                    yield Button("Create from example", id="engine-create")
                yield open_button
                yield Button("Save", id="engine-save", variant="primary")
                yield Button("Close", id="engine-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id or ""
        if button == "engine-close":
            self.dismiss(None)
            return
        if button == "engine-open":
            try:
                _open_in_editor(self.path)
            except Exception as exc:
                self.app.notify(f"Could not open the editor: {exc}", severity="error")
            else:
                self.app.notify(f"Opened {self.path.name} in the default app.")
            return
        if button == "engine-create":
            try:
                shutil.copyfile(self._example_path(), self.path)
            except Exception as exc:
                self.app.notify(f"Could not create the config: {exc}", severity="error")
                return
            self.query_one("#engine-preview", Static).update(
                Text(mask_config_text(self.path)))
            self.query_one("#engine-file-state", Static).update("exists")
            open_button = self.query_one("#engine-open", Button)
            open_button.disabled = False
            create_buttons = self.query("#engine-create")
            if create_buttons:
                create_buttons.first(Button).display = False
            self.app.notify(f"Created {self.path.name} from the example.")
            return
        if button == "engine-save":
            raw = self.query_one("#engine-limit", Input).value.strip()
            try:
                value = int(raw)
            except ValueError:
                self.app.notify("Concurrency must be a number.", severity="warning")
                return
            if not 1 <= value <= 16:
                self.app.notify("Concurrency must be between 1 and 16.",
                                severity="warning")
                return
            self.dismiss((self.engine, value))

    def action_close(self) -> None:
        self.dismiss(None)


class LogsScreen(ModalScreen[None]):
    """Scrollback of captured log records (Ctrl+L)."""

    BINDINGS = [("escape", "dismiss_logs", "Close")]

    def __init__(self, records: list[tuple[int, str]]) -> None:
        super().__init__()
        self.records = records

    def compose(self) -> ComposeResult:
        with Container(id="logs-box"):
            yield Static("Logs", classes="modal-title")
            yield RichLog(id="logs-modal", markup=True, highlight=False)

    def on_mount(self) -> None:
        log = self.query_one("#logs-modal", RichLog)
        for level, message in self.records:
            color = TUI_THEME.error if level >= logging.ERROR else (
                TUI_THEME.warning if level >= logging.WARNING else MUTED)
            log.write(f"[{color}]{escape(message)}[/]")

    def action_dismiss_logs(self) -> None:
        self.dismiss(None)


class DownloadCard(Container):
    """One active download: title, aligned metrics, optional status line."""

    can_focus = True

    class Selected(Message):
        """Posted when the user clicks a download card."""

        def __init__(self, slot_id: int) -> None:
            self.slot_id = slot_id
            super().__init__()

    def __init__(self, slot: GuiDownloadSlot) -> None:
        super().__init__(classes="download-card")
        self.slot_id = slot.slot_id

    def on_click(self, event: events.Click) -> None:
        self.focus()
        self.post_message(self.Selected(self.slot_id))
        event.stop()

    def compose(self) -> ComposeResult:
        sid = self.slot_id
        yield Static("", id=f"dl-title-{sid}", classes="dl-title")
        with Horizontal(classes="dl-metrics"):
            yield ProgressBar(total=100.0, show_eta=False, show_percentage=False,
                              id=f"dl-bar-{sid}", classes="dl-bar")
            yield Static("", id=f"dl-pct-{sid}", classes="dl-pct")
            yield Static("", id=f"dl-speed-{sid}", classes="dl-speed")
            yield Static("", id=f"dl-eta-{sid}", classes="dl-eta")
            yield Static("", id=f"dl-size-{sid}", classes="dl-size")
        with Horizontal(classes="dl-foot"):
            yield Static("", id=f"dl-count-{sid}", classes="dl-count")
            yield Static("", id=f"dl-file-{sid}", classes="dl-file")
            yield Static("", id=f"dl-status-{sid}", classes="dl-status")

    def update_from(self, slot: GuiDownloadSlot) -> None:
        sid = self.slot_id
        color = _engine_color(slot.backend)
        selected = getattr(self.app, "_selected_slot", None) == self.slot_id
        self.styles.border_left = ("thick", "#efe9ff" if selected else color)
        self.styles.background_tint = Color.parse(color).with_alpha(0.07)
        slug = re.sub(r"[^a-z0-9]+", "-", (slot.backend or "auto").lower()).strip("-") or "auto"
        for existing in list(self.classes):
            if existing.startswith("engine-"):
                self.remove_class(existing)
        self.add_class(f"engine-{slug}")
        site = self._site(slot)
        title = slot.title if slot.title and slot.title != slot.url else (
            slot.file_name or slot.url)
        detail = slot.file_name or ""
        message = slot.status_message or ""
        if not detail and message and re.search(r"\.[A-Za-z0-9]{1,5}$", message):
            detail, message = message, ""
        elif detail and message == detail:
            message = ""
        self.query_one(f"#dl-title-{sid}", Static).update(
            f"[{color} bold]{escape(slot.backend or 'auto')}[/]  [dim]{escape(site)}[/]  "
            f"{escape(title)}"
        )
        self.query_one(f"#dl-file-{sid}", Static).update(escape(detail))
        count = f"{slot.file_index or 0}/{slot.total_files}" if slot.total_files else ""
        self.query_one(f"#dl-count-{sid}", Static).update(
            f"[dim {color}]{count}[/]" if count else "")
        percent = slot.percent
        self.query_one(f"#dl-bar-{sid}", ProgressBar).progress = percent or 0.0
        self.query_one(f"#dl-pct-{sid}", Static).update(
            f"[bold {color}]{percent:5.1f}%[/]" if percent is not None
            else f"[dim {color}]  --%[/]")
        self.query_one(f"#dl-speed-{sid}", Static).update(
            f"{format_bytes(int(slot.speed_bytes_sec))}/s" if slot.speed_bytes_sec else "--/s")
        eta = slot.eta_seconds
        if eta and eta > 0:
            minutes, seconds = divmod(int(eta), 60)
            eta_text = f"{minutes:02d}:{seconds:02d}"
        else:
            eta_text = "--:--"
        self.query_one(f"#dl-eta-{sid}", Static).update(f"ETA {eta_text}")
        total = slot.total_bytes
        size = f"{format_bytes(slot.downloaded_bytes)} / " + (
            format_bytes(total) if total else "??")
        self.query_one(f"#dl-size-{sid}", Static).update(size)
        if slot.error_message:
            status = f"[red]{escape(slot.error_message)}[/]"
        else:
            bits: List[str] = []
            phase = slot.phase or ""
            if phase and phase != "downloading":
                phase_color = "#fbbf24" if phase in (
                    "resolving", "waiting", "queued", "preparing") else MUTED
                bits.append(f"[{phase_color}]{escape(phase)}[/]")
            if message:
                bits.append(f"[{MUTED}]{escape(message)}[/]")
            status = "  ".join(bits)
        self.query_one(f"#dl-status-{sid}", Static).update(status)

    @staticmethod
    def _site(slot: GuiDownloadSlot) -> str:
        raw = (slot.extractor or "").strip()
        if raw:
            return raw
        try:
            return URLRouter.get_host_identifier(slot.url, slot.backend)
        except Exception:
            return (slot.backend or "").replace("-dl", "")


class MultiDlTui(App[None]):
    TITLE = "MULTI_DOWNLOADER"
    CSS_PATH = "app.tcss"
    ENABLE_COMMAND_PALETTE = True

    BINDINGS = [
        ("ctrl+1", "activate('tab-add')", "Add"),
        ("ctrl+2", "activate('tab-downloads')", "Downloads"),
        ("ctrl+3", "activate('tab-queue')", "Queue"),
        ("ctrl+4", "activate('tab-failed')", "Failed"),
        ("ctrl+5", "activate('tab-archive')", "Archived"),
        ("ctrl+6", "activate('tab-settings')", "Settings"),
        ("a", "focus_input", "Add link"),
        ("s", "stop_batch", "Stop"),
        ("r", "retry_failed", "Retry"),
        ("ctrl+l", "show_logs", "Logs"),
        ("ctrl+w", "toggle_watch", "Watch"),
        ("x", "stop_selected", "Stop card"),
        ("delete", "stop_selected", "Stop card"),
        ("ctrl+q", "quit", "Quit"),
    ]

    def __init__(
        self,
        config: Optional[ConfigManager] = None,
        queue_manager: Optional[QueueManager] = None,
        archive: Optional[ArchiveManager] = None,
        router: Optional[URLRouter] = None,
        dispatcher: Optional[QueueDispatcher] = None,
        *,
        run_dispatcher: bool = True,
        demo: bool = False,
    ) -> None:
        super().__init__()
        self.register_theme(TUI_THEME)
        self.theme = TUI_THEME.name
        self._demo = demo
        if demo:
            # Fake cards only: keep all state in a throw-away directory and never
            # start the dispatcher.
            demo_dir = Path(tempfile.mkdtemp(prefix="multi-dl-demo-"))
            self.config = config or ConfigManager(demo_dir / "config.json")
            self.queue = queue_manager or QueueManager(demo_dir / "queue.json")
            archive = archive or ArchiveManager(demo_dir / "archive.db")
            run_dispatcher = False
        else:
            self.config = config or ConfigManager()
            self.queue = queue_manager or QueueManager()
            archive = archive or ArchiveManager(self.config.archive_db_path)
        self.archive = archive
        self.router = router or URLRouter.create_default(config=self.config)
        self.dispatcher = dispatcher or QueueDispatcher(
            config=self.config, queue_manager=self.queue,
            archive=self.archive, router=self.router)
        self.tracker = GuiMultiBarTracker()
        self.run_dispatcher = run_dispatcher

        self._runner: Optional[asyncio.Task] = None
        self._runner_lock = asyncio.Lock()
        self._auto_run = False
        self._runner_state = "Idle"
        self._tick_busy = False
        self._tick_timer = None
        self._demo_timer = None
        self._task_options: Dict[str, Any] = {}
        self._settings_snapshot: Dict[str, Any] = {}
        self._cards: Dict[int, DownloadCard] = {}
        self._demo_slots: List[Dict[str, Any]] = []
        self._selected_slot: Optional[int] = None
        self._priority_flash: Optional[Tuple[str, bool]] = None
        self._priority_flash_timer = None
        self._save_candidates: List[str] = []
        self._queue_signature: List[tuple] = []
        self._queue_widths: Optional[Dict[str, int]] = None
        self._failed_widths: Optional[Dict[str, int]] = {"link": 36, "error": 52}
        self._archive_widths: Optional[Dict[str, int]] = {"file": 48, "engine": 10, "site": 12, "size": 9, "downloaded": 16}
        self._archive_signature: Optional[tuple] = None
        self._archive_query = ""
        self._archive_limit = ARCHIVE_PAGE_SIZE
        self._archive_has_more = False
        self._archive_loading = False
        self._failed_signature: Optional[tuple] = None
        self._watch: Optional[ClipboardWatcherController] = None
        self._watch_on = False
        self._log_handler = QueueLogHandler()
        self._log_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        self._saved_stdout = None
        self._saved_stderr = None
        self._stdout_capture: Optional[_TuiLogStream] = None
        self._stderr_capture: Optional[_TuiLogStream] = None
        self._engine_update_running = False
        self._engine_update_status = ""

    # ------------------------------------------------------------- layout

    def notify(self, message: str, *, title: str = "",
               severity: str = "information", timeout: Optional[float] = None,
               markup: bool = True) -> None:
        """Show a toast, using the configured duration unless one is given."""
        if timeout is None:
            timeout = self._notification_timeout()
        super().notify(message, title=title, severity=severity,
                       timeout=timeout, markup=markup)

    def _notification_timeout(self) -> float:
        try:
            value = float(self.config.get("general", "notification_timeout", 4))
        except (TypeError, ValueError):
            return 4.0
        return max(1.0, min(60.0, value))

    def _on_notify(self, event) -> None:
        """Keep one notification, replacing the rack immediately."""
        self._notifications.clear()
        if self.screen_stack:
            for rack in self.screen.query("#textual-toastrack"):
                for child in list(rack.children):
                    child.remove()
        super()._on_notify(event)

    def compose(self) -> ComposeResult:
        with Vertical(id="frame"):
            with Vertical(id="header-box"):
                with Horizontal(id="title-row"):
                    yield Static(self._wordmark(), id="wordmark")
                    yield Static(self._version_line(), id="version")
                yield Static(self._diagnostics(), id="diagnostics")
            with Horizontal(id="tabbar"):
                yield Tabs(
                    Tab("Add Links", id="nav-add"),
                    Tab("Downloads", id="nav-downloads"),
                    Tab("Queue", id="nav-queue"),
                    Tab("Failed", id="nav-failed"),
                    Tab("Archived", id="nav-archive"),
                    Tab("Settings", id="nav-settings"),
                    active="nav-add",
                    id="tabs",
                )
                yield Button("Quit", id="btn-quit")
            with ContentSwitcher(initial="tab-add", id="content"):
                with Vertical(id="tab-add", classes="tab-pane"):
                    yield from self._compose_add()
                with Vertical(id="tab-downloads", classes="tab-pane"):
                    yield from self._compose_downloads()
                with Vertical(id="tab-queue", classes="tab-pane"):
                    yield from self._compose_queue()
                with Vertical(id="tab-failed", classes="tab-pane"):
                    yield from self._compose_failed()
                with Vertical(id="tab-archive", classes="tab-pane"):
                    yield from self._compose_archive()
                with Vertical(id="tab-settings", classes="tab-pane"):
                    yield from self._compose_settings()
            with Horizontal(id="bottom"):
                yield Static("", id="status-left")
                yield Static(self._status_hints(), id="status-hints")
                yield Button("○ watch", id="btn-watch")

    def _wordmark(self) -> Text:
        mark = Text()
        word = "Multi-Downloader"
        start_rgb, end_rgb = (236, 228, 255), (124, 58, 237)
        total = max(1, len(word) - 1)
        for index, char in enumerate(word):
            mix = index / total
            rgb = tuple(round(start_rgb[i] + (end_rgb[i] - start_rgb[i]) * mix) for i in range(3))
            mark.append(char, style=f"bold #{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}")
        return mark

    def _version_line(self) -> Text:
        return Text(f"⚡ v{self.config.get('version', '')}", style=f"bold {TUI_THEME.accent}")

    def _diagnostics(self) -> Text:
        ffmpeg = "ok" if shutil.which("ffmpeg") else "missing"
        engines = len(getattr(self.router, "backends", {}))
        po = "auto" if self.config.get("yt_dlp", "auto_start_po_provider", True) else "off"
        download_dir = self.config.get("general", "download_dir", "downloads")
        ffmpeg_bit = "[green]ok[/]" if ffmpeg == "ok" else "[red]missing[/]"
        po_bit = "[green]auto[/]" if po == "auto" else "[yellow]off[/]"
        return Text.from_markup(
            f"FFmpeg: {ffmpeg_bit}  ·  Engines: [bold {TUI_THEME.accent}]{engines}[/]"
            f"  ·  PO: {po_bit}  ·  dir: {escape(download_dir)}",
            style=MUTED,
        )

    def _compose_add(self) -> ComposeResult:
        with Vertical(classes="pane"):
            yield Static(
                "Paste links · Enter downloads · Ctrl+J new line · right-click pastes.",
                classes="hint")
            area = LinkInput(soft_wrap=True, id="link-input")
            area.border_title = "Paste links"
            yield area
            yield Static("", id="add-preview", classes="hint")
            yield Static("", id="last-used", classes="hint")
            with Horizontal(classes="actions", id="add-actions"):
                yield Button("Filter", id="btn-advanced")
                yield Button("Save For Later", id="btn-save-later")
                yield Button("Download", id="btn-download", variant="primary")

    def _compose_queue(self) -> ComposeResult:
        with Vertical(classes="pane"):
            table = QueueTable(id="queue-table", cursor_type="row", zebra_stripes=False)
            table.add_column("#", width=3, key="idx")
            table.add_column("Engine", width=10, key="engine")
            table.add_column("Link", width=35, key="link")
            table.add_column("Host", width=16, key="host")
            table.add_column("Destination", width=25, key="dest")
            table.add_column("Priority", width=8, key="priority")
            yield table
            with Horizontal(classes="actions queue-actions"):
                yield Button("Load Save", id="btn-queue-load")
                yield Static("", classes="actions-fill")
                yield Button("Remove", id="btn-queue-remove")
                yield Button("Retry failed", id="btn-queue-retry")
                yield Button("Resume", id="btn-queue-start", variant="primary")

    def _compose_downloads(self) -> ComposeResult:
        with Vertical(classes="pane"):
            yield VerticalScroll(id="active-list")
            yield Static("No active downloads.", id="downloads-empty", classes="hint")

    def _compose_failed(self) -> ComposeResult:
        with Vertical(classes="pane"):
            table = DataTable(id="failed-table", cursor_type="row", zebra_stripes=False)
            table.add_column("#", width=3, key="idx")
            table.add_column("Engine", width=10, key="engine")
            table.add_column("Link", width=36, key="link")
            table.add_column("Error", width=52, key="error")
            yield table
            with Horizontal(classes="actions"):
                yield Button("Clear failed", id="btn-failed-clear")
                yield Button("Details", id="btn-failed-details")
                yield Button("Retry all", id="btn-failed-retry-all")
                yield Button("Retry selected", id="btn-failed-retry", variant="primary")

    def _compose_archive(self) -> ComposeResult:
        with Vertical(classes="pane"):
            with Horizontal(classes="archive-top"):
                yield Input(placeholder="Search file names or URLs…", id="archive-search")
                yield Button("Refresh", id="btn-archive-refresh")
            table = DataTable(id="archive-table", cursor_type="row", zebra_stripes=False)
            table.add_column("File", width=48, key="file")
            table.add_column("Engine", width=10, key="engine")
            table.add_column("Site", width=12, key="site")
            table.add_column("Size", width=9, key="size")
            table.add_column("Downloaded", width=16, key="downloaded")
            yield table
            yield Static("No archived files yet.", id="archive-empty", classes="hint")

    def _compose_settings(self) -> ComposeResult:
        with Vertical(classes="pane"):
            with VerticalScroll(classes="settings-scroll"):
                with Vertical(classes="settings-group"):
                    yield Static("General", classes="group-title")
                    with Horizontal(classes="settings-row"):
                        yield Label("Download directory")
                        yield Input(value=str(self.config.download_dir), id="set-download-dir")
                    with Horizontal(classes="settings-row settings-pair"):
                        with Horizontal(classes="settings-field"):
                            yield Label("Concurrent downloads")
                            yield Input(
                                value=str(self.config.get("general", "concurrent_downloads", 3)),
                                id="set-concurrency")
                        with Horizontal(classes="settings-field settings-field-right"):
                            yield Label("Min free space (MB)")
                            yield Input(
                                value=str(self.config.get("general", "min_free_space_mb", 500)),
                                id="set-min-free")
                with Vertical(classes="settings-group"):
                    yield Static("Network", classes="group-title")
                    proxy = self.config.get("network", "proxy", "")
                    with Horizontal(classes="settings-row"):
                        yield Label("Proxy")
                        yield Input(value="••••••••" if proxy else "", password=True,
                                    id="set-proxy")
                    with Horizontal(classes="settings-row"):
                        yield Label("Allow private hosts")
                        yield Checkbox(value=bool(self.config.get("network", "allow_private_hosts", False)),
                                       id="set-private", compact=True)
                with Vertical(classes="settings-group"):
                    yield Static("Notifications", classes="group-title")
                    with Horizontal(classes="settings-row settings-pair"):
                        with Horizontal(classes="settings-field"):
                            yield Label("Completion chime")
                            yield Checkbox(value=bool(self.config.notifications_enabled),
                                           id="set-notify", compact=True)
                        with Horizontal(classes="settings-field settings-field-right"):
                            yield Label("Notification duration (s)")
                            yield Input(
                                value=f"{float(self.config.get('general', 'notification_timeout', 4)):g}",
                                id="set-notify-timeout")
                with Vertical(classes="settings-group"):
                    yield Static("Engines", classes="group-title")
                    yield Static("Per-engine concurrency and native config files.",
                                 classes="hint")
                    with Horizontal(classes="settings-row settings-pair"):
                        with Horizontal(classes="settings-field"):
                            yield Label("Engine settings")
                            yield Button("Open…", id="btn-engine-settings")
                        with Horizontal(classes="settings-field settings-field-right"):
                            yield Label("Engine updates")
                            yield Button("Update engines", id="btn-engine-update")
                yield Static("Secrets stay masked; auth/API keys are managed by the CLI wizard.",
                             classes="hint")
            with Horizontal(classes="actions settings-footer"):
                yield Static("", id="settings-dirty", classes="settings-dirty")
                yield Button("Revert", id="btn-settings-revert")
                yield Button("Save", id="btn-save", variant="primary")
                yield Button("Open auth wizard (CLI)", id="btn-auth")

    def _keybar(self) -> Text:
        return self._status_hints()

    def _status_hints(self) -> Text:
        bar = Text()
        bar.append("^p", style=f"bold {TUI_THEME.accent}")
        bar.append(" Commands", style=MUTED)
        return bar

    # ------------------------------------------------------------- lifecycle

    async def on_mount(self) -> None:
        root = logging.getLogger()
        root.addHandler(self._log_handler)
        if root.level > logging.INFO:
            root.setLevel(logging.INFO)
        self._saved_stdout, self._saved_stderr = sys.stdout, sys.stderr
        self._stdout_capture = _TuiLogStream("stdout")
        self._stderr_capture = _TuiLogStream("stderr")
        sys.stdout = self._stdout_capture
        sys.stderr = self._stderr_capture
        logging.captureWarnings(True)
        self.query_one("#link-input", TextArea).border_title = "Paste links"
        self.query_one("#link-input", TextArea).focus()
        self._tick_timer = self.set_interval(0.5, self._tick)
        await self._refresh_downloads()
        await self._refresh_queue()
        await self._refresh_failed()
        await self._refresh_archive()
        await self._refresh_status()
        self._update_watch_button()
        self._capture_settings_snapshot()
        self.query_one("#add-preview", Static).display = False
        self.query_one("#last-used", Static).display = False
        if self._demo:
            self._seed_demo()
            self._demo_timer = self.set_interval(0.5, self._demo_tick)
            await self._refresh_downloads()

    def _seed_demo(self) -> None:
        demos = (
            ("yt-dlp", "https://youtu.be/eMys566gEbg", "Lo-fi beats mix — 1 hour",
             "lo-fi_beats_mix_01.mp4", 51.0, "downloading", "Downloading"),
            ("gallery-dl", "https://nhentai.net/g/633508/",
             "703304 [Calm White (Mashiro Shirako)] Yappari Kimi o Haramase...",
             "nhentai_703304_003.jpg", 82.0, "downloading", "Downloading"),
            ("anypic-dl", "https://knowyourmeme.com/photos/123", "trollface.png",
             None, 0.0, "resolving", "PO-TOKEN: generating token via sidecar"),
        )
        total = 112_000_000
        for index, (engine, url, title, file_name, percent, phase, message) in enumerate(demos):
            sid = self.tracker.assign_slot(f"demo-{index}", engine, url)
            self.tracker.update_slot(
                sid, percent=percent, downloaded=int(total * percent / 100),
                total=total, speed=1_200_000, title=title, file_name=file_name,
                phase=phase, status_message=message,
                file_index=index + 1, total_files=len(demos),
            )
            self._demo_slots.append({"sid": sid, "percent": percent, "phase": phase})

    def _demo_tick(self) -> None:
        total = 112_000_000
        for slot in self._demo_slots:
            if slot["phase"] != "downloading":
                continue
            slot["percent"] = 5.0 if slot["percent"] >= 99 else slot["percent"] + 1.5
            percent = slot["percent"]
            self.tracker.update_slot(
                slot["sid"], percent=percent, downloaded=int(total * percent / 100),
                total=total, speed=1_200_000, phase="downloading",
            )

    async def on_unmount(self) -> None:
        for timer in (self._tick_timer, self._demo_timer,
                      self._priority_flash_timer):
            if timer is not None:
                timer.stop()
        for capture in (self._stdout_capture, self._stderr_capture):
            if capture is not None:
                capture.flush()
        logging.captureWarnings(False)
        if self._saved_stdout is not None:
            sys.stdout = self._saved_stdout
        if self._saved_stderr is not None:
            sys.stderr = self._saved_stderr
        self._saved_stdout = None
        self._saved_stderr = None
        logging.getLogger().removeHandler(self._log_handler)
        if self._watch is not None:
            await self._watch.shutdown()

    # ------------------------------------------------------------- data

    def _allow_private(self) -> bool:
        return bool(self.config.get("network", "allow_private_hosts", False))

    def _destination(self, item: QueueItem) -> str:
        target = Path(str(self.config.get("general", "download_dir", "downloads")))
        if self.config.get("general", "organize_by_backend", True):
            target = target / safe_name(item.backend or "misc")
        if (self.config.get("general", "organize_by_site", True)
                and item.backend != "gallery-dl"):
            host = URLRouter.get_host_identifier(item.url, item.backend or "")
            target = target / safe_name(host)
        return str(target)

    async def _tick(self) -> None:
        if self._tick_busy:
            return
        self._tick_busy = True
        try:
            if self._runner is not None and self._runner.done():
                runner, self._runner = self._runner, None
                self._runner_state = "Idle"
                self._update_queue_control()
                self._report_batch(runner)
            if (self._auto_run and self._runner is None
                    and await run_blocking(self.queue.count_remaining) > 0):
                await self._ensure_runner()
            await self._refresh_status()
            await self._refresh_queue()
            await self._refresh_failed()
            await self._refresh_downloads()
            archive_table = self.query_one("#archive-table", DataTable)
            if (archive_table.size.width >= 40
                    and self._archive_column_widths(archive_table) != self._archive_widths):
                await self._refresh_archive()
            if (archive_table.row_count and self._archive_has_more
                    and not self._archive_loading
                    and archive_table.virtual_size.height > archive_table.size.height
                    and archive_table.scroll_offset.y + archive_table.size.height
                        >= archive_table.virtual_size.height - 2):
                await self._load_more_archive()
        except NoMatches:
            # A timer tick can race with suspend/shutdown after the screen is gone.
            return
        finally:
            self._tick_busy = False

    def _format_status_bar(
        self, active: int, queued: int, failed: int, speed: float,
    ) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        sep = "  ·  "
        if self._engine_update_running or self._engine_update_status:
            msg = self._engine_update_status or "Updating: engines · checking…"
            update_style = (
                f"bold {TUI_THEME.warning}"
                if "FAIL" in msg
                else f"bold {TUI_THEME.accent}"
            )
            text.append(msg, style=update_style)
        elif active > 0:
            text.append(str(active), style=f"bold {TUI_THEME.accent}")
            text.append(" Downloading", style=MUTED)
            if queued > 0:
                text.append(sep, style=MUTED)
                text.append(str(queued), style=f"bold {TUI_THEME.accent}")
                text.append(" Queue", style=MUTED)
            if failed > 0:
                text.append(sep, style=MUTED)
                text.append(str(failed), style=f"bold {TUI_THEME.error}")
                text.append(" Failed", style=MUTED)
            text.append(sep, style=MUTED)
            text.append(f"{format_bytes(int(speed))}/s", style=f"bold {TUI_THEME.success}")
            if self._runner_state in ("Paused", "Stopping"):
                text.append(f"{sep}{self._runner_state}", style=f"bold {TUI_THEME.warning}")
            return text
        else:
            if self._runner_state in ("Paused", "Stopping"):
                text.append(self._runner_state, style=f"bold {TUI_THEME.warning}")
            else:
                text.append("Idle", style=MUTED)
        if queued > 0:
            text.append(sep, style=MUTED)
            text.append(str(queued), style=f"bold {TUI_THEME.accent}")
            text.append(" Queue", style=MUTED)
        if failed > 0:
            text.append(sep, style=MUTED)
            text.append(str(failed), style=f"bold {TUI_THEME.error}")
            text.append(" Failed", style=MUTED)
        return text

    async def _refresh_status(self) -> None:
        stats = await run_blocking(self.queue.stats)
        slots, _history = self.tracker.snapshot()
        speed = sum(s.speed_bytes_sec or 0 for s in slots.values() if s.status == "active")
        active = sum(1 for s in slots.values() if s.status == "active")
        by_status = stats.get("by_status", {})
        queued = by_status.get(TaskStatus.QUEUED.value, 0) + by_status.get(TaskStatus.PENDING.value, 0)
        failed = by_status.get(TaskStatus.FAILED.value, 0)
        text = self._format_status_bar(active, queued, failed, speed)
        self.query_one("#status-left", Static).update(text)
        self._update_queue_control()

    def _queue_column_widths(self, table: DataTable) -> Dict[str, int]:
        # Reserve one cell for a vertical scrollbar so fitting never causes a
        # horizontal one. 33 = padding (2 x 6 columns) + #/Engine/Priority.
        usable = max(40, table.size.width - 2)
        free = usable - 33
        host = min(16, max(8, free // 4))
        dest = min(28, max(10, free // 3))
        link = max(10, free - host - dest)
        return {"link": link, "host": host, "dest": dest}

    def _fit_queue_columns(self, table: DataTable) -> bool:
        if table.size.width < 40:
            return False
        widths = self._queue_column_widths(table)
        if widths == self._queue_widths:
            return False
        self._queue_widths = widths
        table.clear(columns=True)
        table.add_column("#", width=3, key="idx")
        table.add_column("Engine", width=10, key="engine")
        table.add_column("Link", width=widths["link"], key="link")
        table.add_column("Host", width=widths["host"], key="host")
        table.add_column("Destination", width=widths["dest"], key="dest")
        table.add_column("Priority", width=8, key="priority")
        return True

    async def _refresh_queue(self) -> None:
        table = self.query_one("#queue-table", DataTable)
        if self._fit_queue_columns(table):
            self._queue_signature = None
        items = await run_blocking(self.queue.list_all)
        pending = [i for i in items if i.status in (TaskStatus.QUEUED, TaskStatus.PENDING)]
        signature = [(i.id, i.status.value, i.url, i.priority) for i in pending]
        if signature != self._queue_signature:
            self._queue_signature = signature
            table.clear()
            for index, item in enumerate(pending, start=1):
                table.add_row(
                    str(index),
                    Text(item.backend or "auto", style=f"bold {_engine_color(item.backend)}"),
                    item.url,
                    self._host(item.url),
                    self._destination(item),
                    self._priority_cell(item.priority, item.id),
                    key=item.id,
                )

    @staticmethod
    def _host(url: str) -> str:
        try:
            host = urlparse(url).hostname or ""
        except ValueError:
            return ""
        return host[4:] if host.startswith("www.") else host

    def _priority_cell(self, priority: int, item_id: str = "") -> Text:
        cell = Text()
        flash = self._priority_flash
        top_pressed = flash is not None and flash[0] == item_id and flash[1]
        bottom_pressed = flash is not None and flash[0] == item_id and not flash[1]
        pressed = "bold #17131f on #c4b5fd"
        top_style = pressed if top_pressed else (
            f"bold {TUI_THEME.accent}" if priority > 0 else MUTED)
        bottom_style = pressed if bottom_pressed else (
            f"bold {TUI_THEME.accent}" if priority < 0 else MUTED)
        cell.append("▲", style=top_style)
        cell.append(" ", style=MUTED)
        cell.append("▼", style=bottom_style)
        return cell

    def _failed_column_widths(self, table: DataTable) -> Dict[str, int]:
        usable = max(40, table.size.width - 2)
        # 21 = padding (2 x 4 columns) + #/Engine content widths.
        free = max(26, usable - 21)
        link = max(16, min(48, (free * 2) // 5))
        error = max(12, free - link)
        return {"link": link, "error": error}

    def _fit_failed_columns(self, table: DataTable) -> bool:
        if table.size.width < 40:
            return False
        widths = self._failed_column_widths(table)
        if widths == self._failed_widths:
            return False
        self._failed_widths = widths
        table.clear(columns=True)
        table.add_column("#", width=3, key="idx")
        table.add_column("Engine", width=10, key="engine")
        table.add_column("Link", width=widths["link"], key="link")
        table.add_column("Error", width=widths["error"], key="error")
        return True

    async def _refresh_failed(self) -> None:
        table = self.query_one("#failed-table", DataTable)
        if self._fit_failed_columns(table):
            self._failed_signature = None
        widths = self._failed_widths or self._failed_column_widths(table)
        items = await run_blocking(self.queue.list_all, TaskStatus.FAILED)
        signature = (widths["link"], widths["error"],
                     tuple((i.id, i.error_message or "") for i in items))
        if signature != self._failed_signature:
            self._failed_signature = signature
            table.clear()
            for index, item in enumerate(items, start=1):
                reason = error_reason(item.error_message or "")
                table.add_row(
                    str(index),
                    Text(item.backend or "auto", style=f"bold {_engine_color(item.backend)}"),
                    truncate_to_width(item.url, widths["link"]),
                    Text(truncate_to_width(reason, widths["error"]),
                         style=TUI_THEME.error),
                    key=item.id,
                )

    async def _refresh_downloads(self) -> None:
        slots, _history = self.tracker.snapshot()
        active = {sid: slot for sid, slot in slots.items() if slot.status == "active"}
        for sid in list(self._cards):
            if sid not in active:
                self._cards.pop(sid).remove()
        for sid, slot in active.items():
            card = self._cards.get(sid)
            if card is None:
                card = DownloadCard(slot)
                self._cards[sid] = card
                await self.query_one("#active-list", VerticalScroll).mount(card)
            card.update_from(slot)
        if self._selected_slot not in active:
            self._selected_slot = None
        self.query_one("#downloads-empty", Static).display = not active

    def _archive_column_widths(self, table: DataTable) -> Dict[str, int]:
        usable = max(40, table.size.width - 2)
        # 57 = padding (2 x 5 columns) + Engine/Site/Size/Downloaded content.
        file_width = max(16, usable - 57)
        return {"file": file_width, "engine": 10, "site": 12, "size": 9,
                "downloaded": 16}

    def _fit_archive_columns(self, table: DataTable) -> bool:
        if table.size.width < 40:
            return False
        widths = self._archive_column_widths(table)
        if widths == self._archive_widths:
            return False
        self._archive_widths = widths
        table.clear(columns=True)
        table.add_column("File", width=widths["file"], key="file")
        table.add_column("Engine", width=widths["engine"], key="engine")
        table.add_column("Site", width=widths["site"], key="site")
        table.add_column("Size", width=widths["size"], key="size")
        table.add_column("Downloaded", width=widths["downloaded"], key="downloaded")
        return True

    async def _refresh_archive(self, query: Optional[str] = None,
                               *, reset: bool = False) -> None:
        table = self.query_one("#archive-table", DataTable)
        if query is not None and (reset or query != self._archive_query):
            self._archive_query = query
            self._archive_limit = ARCHIVE_PAGE_SIZE
            self._archive_signature = None
            reset = True
        old_scroll = 0 if reset else int(table.scroll_offset.y)
        if self._fit_archive_columns(table):
            self._archive_signature = None
        widths = self._archive_widths or self._archive_column_widths(table)
        limit = self._archive_limit
        if self._archive_query:
            rows = await run_blocking(self.archive.search, self._archive_query,
                                      limit=limit + 1)
        else:
            rows = await run_blocking(self.archive.list_recent, limit + 1)
        self._archive_has_more = len(rows) > limit
        entries = rows[:limit]
        signature = (widths["file"], widths["engine"], widths["site"],
                     tuple((entry.url, entry.file_name, entry.file_size,
                            entry.source_site, str(entry.downloaded_at))
                           for entry in entries))
        if signature != self._archive_signature:
            self._archive_signature = signature
            table.clear()
            for entry in entries:
                size = Text(format_bytes(entry.file_size) if entry.file_size else "—",
                            justify="right")
                when = (entry.downloaded_at.strftime("%Y-%m-%d %H:%M")
                        if hasattr(entry.downloaded_at, "strftime")
                        else str(entry.downloaded_at)[:16])
                table.add_row(
                    truncate_to_width(entry.file_name or "—", widths["file"]),
                    Text(truncate_to_width(entry.backend or "—", widths["engine"]), style=f"bold {_engine_color(entry.backend)}"),
                    truncate_to_width(entry.source_site or "—", widths["site"]),
                    size,
                    Text(when, justify="right"),
                )
            if old_scroll:
                table.scroll_to(y=old_scroll, animate=False)
        self.query_one("#archive-empty", Static).display = not entries

    async def _load_more_archive(self) -> None:
        if self._archive_loading or not self._archive_has_more:
            return
        self._archive_loading = True
        try:
            self._archive_limit += ARCHIVE_PAGE_SIZE
            await self._refresh_archive()
        finally:
            self._archive_loading = False

    # ------------------------------------------------------------- runner

    def _report_batch(self, runner: asyncio.Task) -> None:
        """Toast the batch result so skipped duplicates are not silent."""
        if runner.cancelled():
            return
        try:
            report = runner.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # pragma: no cover - defensive
            logging.getLogger(__name__).warning("Batch task failed: %s", exc)
            return
        skipped = int(getattr(report, "skipped_count", 0) or 0)
        failed = int(getattr(report, "failed_count", 0) or 0)
        succeeded = int(getattr(report, "succeeded_count", 0) or 0)
        if not (skipped or failed):
            return
        if skipped and not failed and not succeeded:
            self.notify(
                f"Already downloaded — skipped {skipped} item(s). "
                "Use Advanced → Force re-download to fetch again.",
                severity="information", title="Skipped")
            return
        parts = []
        if succeeded:
            parts.append(f"{succeeded} completed")
        if skipped:
            parts.append(f"{skipped} skipped")
        if failed:
            parts.append(f"{failed} failed")
        self.notify("Batch finished — " + ", ".join(parts),
                    severity="warning" if failed else "information",
                    title="Batch")

    def _has_active_downloads(self) -> bool:
        slots, _history = self.tracker.snapshot()
        has_active_slot = any(s.status == "active" for s in slots.values())
        runner_alive = self._runner is not None and not self._runner.done()
        return has_active_slot or runner_alive or self._runner_state == "Running"

    async def _ensure_runner(self) -> None:
        if not self.run_dispatcher:
            return
        if self._engine_update_running:
            self.notify(
                "Cannot start downloads while engines are updating.",
                severity="warning", title="Engine update")
            return
        async with self._runner_lock:
            if self._runner is not None and not self._runner.done():
                if self.dispatcher.is_paused:
                    self.dispatcher.resume()
                    self._runner_state = "Running"
                return
            if await run_blocking(self.queue.count_remaining) <= 0:
                return
            self.dispatcher.resume()
            self._auto_run = True
            self._runner_state = "Running"
            self._runner = asyncio.create_task(
                self.dispatcher.run(quiet=True, tracker=self.tracker))
            self._update_queue_control()

    def _validate_links(self, urls: List[str]) -> tuple[List[str], List[str]]:
        allowed: List[str] = []
        blocked: List[str] = []
        for raw in urls:
            candidate = unwrap_media_url(str(raw).strip())
            check = check_url(candidate, allow_private=self._allow_private())
            if check.ok:
                allowed.append(candidate)
            else:
                blocked.append(check.reason)
        return allowed, blocked

    async def _ingest(self, urls: List[str], *, start_now: bool) -> List[str]:
        allowed, blocked = self._validate_links(urls)
        if blocked:
            self.notify(f"Blocked {len(blocked)} link(s): {blocked[0]}",
                        severity="warning", title="URL guard")
        if not allowed:
            return []
        added = await run_blocking(
            self.queue.add_batch, allowed,
            priority=10 if start_now else 0,
            options=dict(self._task_options) or None,
            allow_private=self._allow_private(),
        )
        await self._refresh_queue()
        await self._refresh_status()
        if added:
            if start_now:
                await self._ensure_runner()
            self.notify(
                f"Queued {len(added)} link(s)" + (" — starting now" if start_now else ""),
                severity="information")
        return allowed

    def _links_from_input(self) -> List[str]:
        text = self.query_one("#link-input", TextArea).text
        return extract_urls(text)

    async def _add_from_input(self, *, start_now: bool) -> None:
        urls = self._links_from_input()
        if not urls:
            self.notify("Paste at least one link first.", severity="warning")
            return
        added = await self._ingest(urls, start_now=start_now)
        if added:
            self.query_one("#link-input", TextArea).text = ""
            preview = self.query_one("#add-preview", Static)
            preview.update(
                f"{len(added)} link(s) queued"
                + (f" · options: {', '.join(self._task_options)}" if self._task_options else ""))
            preview.display = True
            last_used = self.query_one("#last-used", Static)
            last_used.update(self._last_used_text())
            last_used.display = True

    def _last_used_text(self) -> str:
        if not self._task_options:
            return "Last used: defaults"
        return "Last used: " + ", ".join(f"{k}={v}" for k, v in self._task_options.items())

    # ------------------------------------------------------------ saved lists

    def action_save_later(self) -> None:
        urls = self._links_from_input()
        if not urls:
            self.notify("Paste at least one link first.", severity="warning")
            return
        allowed, blocked = self._validate_links(urls)
        if blocked:
            self.notify(f"Skipped {len(blocked)} blocked link(s): {blocked[0]}",
                        severity="warning", title="URL guard")
        if not allowed:
            return
        self._save_candidates = allowed
        self.push_screen(SaveLinksModal(allowed), self._save_later_result)

    def _save_later_result(self, name: Optional[str]) -> None:
        if not name:
            self._save_candidates = []
            return
        asyncio.create_task(self._save_later(name))

    async def _save_later(self, name: str) -> None:
        urls = self._save_candidates
        self._save_candidates = []
        try:
            added, skipped = await run_blocking(append_save, name, urls)
        except Exception as exc:
            self.notify(f"Could not save: {exc}", severity="error")
            return
        message = f"Saved {added} link(s) to {name}"
        if skipped:
            message += f" · {skipped} skipped"
        self.notify(message, title="Save For Later")

    def action_load_save(self) -> None:
        self.push_screen(LoadSaveModal(), self._load_save_result)

    def _load_save_result(self, name: Optional[str]) -> None:
        if name:
            asyncio.create_task(self._load_saved(name))

    async def _load_saved(self, name: str) -> None:
        try:
            raw = await run_blocking(read_save, name)
        except Exception as exc:
            self.notify(f"Could not load {name}: {exc}", severity="error")
            return
        if not raw:
            self.notify(f"{name} has no links.", severity="warning")
            return
        allowed, _blocked = self._validate_links(raw)
        items = await run_blocking(self.queue.list_all)
        active = {item.url for item in items
                  if item.status in (TaskStatus.QUEUED, TaskStatus.PENDING,
                                     TaskStatus.DOWNLOADING)}
        unique: List[str] = []
        for url in allowed:
            if url in active or url in unique:
                continue
            unique.append(url)
        if not unique:
            self.notify(f"No new links to load from {name}.", severity="information")
            return
        await self._ingest(unique, start_now=True)
        skipped = len(raw) - len(unique)
        message = f"Loaded {len(unique)} link(s) from {name}"
        if skipped:
            message += f" · {skipped} skipped"
        self.notify(message, title="Load Save")

    async def _toggle_queue(self) -> None:
        if self._runner is not None and not self._runner.done():
            if self.dispatcher.is_paused:
                self.dispatcher.resume()
                self._runner_state = "Running"
                self.notify("Queue resumed.", severity="information")
            else:
                self.dispatcher.pause()
                self._runner_state = "Paused"
                self.notify("Queue paused; active downloads continue.",
                            severity="information")
        else:
            self._auto_run = True
            await self._ensure_runner()
            if self._runner is None:
                self.notify("No queued items.", severity="information")
        self._update_queue_control()

    def _update_queue_control(self) -> None:
        try:
            button = self.query_one("#btn-queue-start", Button)
        except Exception:
            return
        if self._runner is not None and not self._runner.done():
            button.label = "Resume" if self.dispatcher.is_paused else "Pause"
        else:
            button.label = "Resume"

    # ------------------------------------------------------------- events

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area.id != "link-input":
            return
        urls = extract_urls(event.text_area.text)
        preview = self.query_one("#add-preview", Static)
        if not urls:
            preview.update("")
            preview.display = False
            return
        preview.display = True
        blocked = 0
        for url in urls:
            if not check_url(unwrap_media_url(url), allow_private=self._allow_private()).ok:
                blocked += 1
        preview.update(f"{len(urls)} link(s) detected"
                       + (f" · {blocked} blocked" if blocked else ""))

    def on_download_card_selected(self, event: DownloadCard.Selected) -> None:
        self._selected_slot = event.slot_id
        for sid, card in self._cards.items():
            slot = self.tracker.slots.get(sid)
            if slot is not None:
                card.update_from(slot)

    def on_link_input_submitted(self, event: LinkInput.Submitted) -> None:
        asyncio.create_task(self._add_from_input(start_now=True))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id or ""
        if button == "btn-download":
            asyncio.create_task(self._add_from_input(start_now=True))
        elif button == "btn-save-later":
            self.action_save_later()
        elif button == "btn-advanced":
            self.push_screen(FilterOptions(self._links_from_input()), self._apply_filters)
        elif button == "btn-queue-load":
            self.action_load_save()
        elif button == "btn-queue-start":
            asyncio.create_task(self._toggle_queue())
        elif button == "btn-queue-remove":
            asyncio.create_task(self._remove_selected())
        elif button == "btn-queue-retry":
            asyncio.create_task(self._retry_failed())
        elif button == "btn-failed-details":
            self.action_show_failed_details()
        elif button == "btn-failed-retry":
            asyncio.create_task(self._retry_selected())
        elif button == "btn-failed-retry-all":
            asyncio.create_task(self._retry_failed())
        elif button == "btn-failed-clear":
            asyncio.create_task(self._clear_failed())
        elif button == "btn-archive-refresh":
            asyncio.create_task(self._refresh_archive(
                self.query_one("#archive-search", Input).value.strip(), reset=True))
        elif button == "btn-engine-settings":
            self.action_engine_settings()
        elif button == "btn-engine-update":
            self.action_update_engines()
        elif button == "btn-settings-revert":
            self._revert_settings()
        elif button == "btn-save":
            asyncio.create_task(self._save_settings())
        elif button == "btn-auth":
            self.action_open_auth_wizard()
        elif button == "btn-watch":
            self.action_toggle_watch()
        elif button == "btn-quit":
            self.exit()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in (
                "set-download-dir", "set-concurrency", "set-min-free",
                "set-proxy", "set-notify-timeout"):
            self._update_settings_dirty()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id in ("set-private", "set-notify"):
            self._update_settings_dirty()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "archive-search":
            asyncio.create_task(self._refresh_archive(event.value.strip(), reset=True))

    def on_queue_table_priority_clicked(self, event: QueueTable.PriorityClicked) -> None:
        asyncio.create_task(self._move_priority(event.item_id, to_top=event.to_top))

    def _apply_filters(self, options: Optional[Dict[str, Any]]) -> None:
        if options is None:
            return
        self._task_options = options
        last_used = self.query_one("#last-used", Static)
        last_used.update(self._last_used_text())
        last_used.display = True

    # ------------------------------------------------------------- actions

    def action_activate(self, tab_id: str) -> None:
        nav_id = "nav-" + tab_id.removeprefix("tab-")
        self.query_one(Tabs).active = nav_id

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        tab_id = event.tab.id or ""
        if tab_id.startswith("nav-"):
            self.query_one(ContentSwitcher).current = "tab-" + tab_id[4:]
            if tab_id == "nav-queue":
                asyncio.create_task(self._refresh_queue())
            elif tab_id == "nav-failed":
                asyncio.create_task(self._refresh_failed())
            elif tab_id == "nav-archive":
                self.call_after_refresh(
                    lambda: asyncio.create_task(self._refresh_archive()))

    def action_focus_input(self) -> None:
        self.action_activate("tab-add")
        self.query_one("#link-input", TextArea).focus()

    def action_stop_selected(self) -> None:
        if self._selected_slot is None:
            self.notify("Click a download card to select it first.",
                        severity="information")
            return
        slot = self.tracker.slots.get(self._selected_slot)
        if slot is None:
            self.notify("That download has already finished.", severity="information")
            self._selected_slot = None
            return
        if self._runner is None or self._runner.done():
            self.notify("Nothing is running.", severity="information")
            return
        if self.dispatcher.cancel_item(slot.task_id):
            self.notify(
                f"Stopped {slot.file_name or slot.title} — retry from Failed to resume.",
                severity="warning")
        else:
            self.notify("Could not stop that download.", severity="error")

    def action_stop_batch(self) -> None:
        self._auto_run = False
        self.dispatcher.resume()
        if self._runner is not None and not self._runner.done():
            self._runner_state = "Stopping"
            self._runner.cancel()
            self.notify("Stopping… active items will be re-queued.", severity="warning")
        else:
            self.notify("Nothing is running.", severity="information")
        self._update_queue_control()

    def action_toggle_watch(self) -> None:
        asyncio.create_task(self._toggle_watch())

    async def _toggle_watch(self) -> None:
        if self._watch is None:
            self._watch = ClipboardWatcherController(
                watcher_factory=lambda: ClipboardWatcher(
                    poll_interval=0.4, play_sound=self.config.notifications_enabled),
                on_urls=self._on_watch_urls,
                poll_interval=0.4,
            )
        if self._watch_on:
            await self._watch.stop()
            self._watch_on = False
            self.notify("Clipboard watch off")
        else:
            if await self._watch.start():
                self._watch_on = True
                self.notify("Clipboard watch on — copied links download automatically")
        self._update_watch_button()

    def _update_watch_button(self) -> None:
        button = self.query_one("#btn-watch", Button)
        button.label = "● watch" if self._watch_on else "○ watch"
        button.set_class(self._watch_on, "on")

    def _on_watch_urls(self, urls: List[str]) -> None:
        asyncio.create_task(self._ingest(urls, start_now=True))

    def action_show_logs(self) -> None:
        self.push_screen(LogsScreen(list(self._log_handler.records)))

    def action_retry_failed(self) -> None:
        asyncio.create_task(self._retry_failed())

    # ------------------------------------------------------------- queue ops

    def _selected_key(self, table_id: str) -> Optional[str]:
        table = self.query_one(f"#{table_id}", DataTable)
        if table.row_count == 0:
            return None
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            return key.value
        except Exception:
            return None

    async def _remove_selected(self) -> None:
        item_id = self._selected_key("queue-table")
        if not item_id:
            self.notify("Select a queue item first.", severity="warning")
            return
        try:
            await run_blocking(self.queue.remove, item_id)
        except Exception as exc:
            self.notify(str(exc), severity="error")
            return
        self._queue_signature = None
        await self._refresh_queue()
        await self._refresh_status()

    def action_show_failed_details(self) -> None:
        item_id = self._selected_key("failed-table")
        if not item_id:
            self.notify("Select a failed item first.", severity="warning")
            return
        item = self.queue.get_item(item_id)
        if item is None:
            self.notify("That failed item no longer exists.", severity="warning")
            return
        self.push_screen(FailureDetailsModal(item))

    async def _retry_selected(self) -> None:
        item_id = self._selected_key("failed-table")
        if not item_id:
            self.notify("Select a failed item first.", severity="warning")
            return
        await run_blocking(self.queue.mark_status, item_id, TaskStatus.QUEUED,
                           error=None)
        self._failed_signature = None
        self._queue_signature = None
        self._auto_run = True
        await self._refresh_failed()
        await self._refresh_queue()
        await self._ensure_runner()
        self.notify("Re-queued 1 item")

    async def _retry_failed(self) -> None:
        count = await run_blocking(self.queue.retry_failed)
        self._failed_signature = None
        self._queue_signature = None
        self._auto_run = True
        await self._refresh_failed()
        await self._refresh_queue()
        await self._ensure_runner()
        self.notify(f"Re-queued {count} failed item(s)")

    async def _move_priority(self, item_id: str, *, to_top: bool) -> None:
        self._priority_flash = (item_id, to_top)
        if self._priority_flash_timer is not None:
            self._priority_flash_timer.stop()
            self._priority_flash_timer = None
        self._queue_signature = None
        await self._refresh_queue()
        items = await run_blocking(self.queue.list_all)
        if not items:
            self._priority_flash = None
            return
        priorities = [item.priority for item in items]
        target = max(priorities) + 1 if to_top else min(priorities) - 1
        moved = await run_blocking(self.queue.set_priority, item_id, target)
        if not moved:
            self._priority_flash = None
            self._queue_signature = None
            await self._refresh_queue()
            return
        self._queue_signature = None
        await self._refresh_queue()
        self._priority_flash_timer = self.set_timer(
            0.35, self._clear_priority_flash)
        self.notify("Moved to top" if to_top else "Moved to bottom",
                    severity="information")

    async def _clear_priority_flash(self) -> None:
        self._priority_flash = None
        self._priority_flash_timer = None
        self._queue_signature = None
        try:
            await self._refresh_queue()
        except NoMatches:
            return

    async def _clear_failed(self) -> None:
        count = await run_blocking(self.queue.clear, TaskStatus.FAILED)
        self._failed_signature = None
        await self._refresh_failed()
        self.notify(f"Cleared {count} failed item(s)")

    def _engine_config_path(self, engine: str) -> Path:
        cfg = self.config.get_backend_config(engine)
        raw = cfg.get("config_file") if isinstance(cfg, dict) else None
        if not raw:
            raw = FALLBACK_CONFIG_FILES.get(engine, f"configs/{engine}.conf")
        path = Path(str(raw))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    def _engine_rows(self) -> List[Tuple[str, int, Path]]:
        return [(engine, self.config.get_engine_limit(engine),
                 self._engine_config_path(engine))
                for engine in ENGINE_ORDER]

    def _auth_command(self) -> List[str]:
        return [sys.executable, str(PROJECT_ROOT / "multi-dl.py"), "auth"]

    def _spawn_auth_window(self) -> Optional[subprocess.Popen]:
        """Open the auth wizard in a separate terminal window, if possible."""
        command = self._auth_command()
        kwargs = {"cwd": str(PROJECT_ROOT)}
        if sys.platform == "win32":
            try:
                return subprocess.Popen(
                    command,
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
                    **kwargs)
            except OSError:
                return None
        if sys.platform == "darwin":
            script = " ".join(shlex.quote(part) for part in command)
            try:
                return subprocess.Popen(
                    ["osascript", "-e",
                     f'tell application "Terminal" to do script "{script}"'],
                    **kwargs)
            except OSError:
                return None
        terminals = (
            ("x-terminal-emulator", ["-e"]),
            ("gnome-terminal", ["--"]),
            ("konsole", ["-e"]),
            ("xfce4-terminal", ["-x"]),
            ("xterm", ["-e"]),
        )
        for name, args in terminals:
            executable = shutil.which(name)
            if not executable:
                continue
            try:
                return subprocess.Popen([executable, *args, *command], **kwargs)
            except OSError:
                continue
        return None

    async def _watch_auth_window(self, process: subprocess.Popen) -> None:
        try:
            code = await asyncio.to_thread(process.wait)
        except Exception as exc:
            self.notify(f"Could not monitor the auth wizard: {exc}",
                        severity="warning", title="CLI wizard")
            return
        self.config.load()
        self.notify(f"Auth wizard finished (exit {code}).", title="CLI wizard")

    def action_open_auth_wizard(self) -> None:
        process = self._spawn_auth_window()
        if process is not None:
            asyncio.create_task(self._watch_auth_window(process))
            self.notify("Auth wizard opened in a new terminal window.",
                        title="CLI wizard")
            return
        command = self._auth_command()
        try:
            with self.suspend():
                subprocess.call(command, cwd=str(PROJECT_ROOT))
        except SuspendNotSupported:
            self.notify(
                "Suspend is not supported here. Run in another terminal: "
                + " ".join(command),
                severity="warning", title="CLI wizard")
            return
        self.config.load()
        self.notify("Auth wizard finished.", title="CLI wizard")

    def action_engine_settings(self) -> None:
        self.push_screen(EngineSettingsModal(self._engine_rows()),
                         self._engine_settings_result)

    def _engine_settings_result(self, engine: Optional[str]) -> None:
        if not engine:
            return
        for name, limit, path in self._engine_rows():
            if name == engine:
                self.push_screen(EngineConfigModal(name, path, limit),
                                 self._engine_config_result)
                return

    def _engine_config_result(self, result: Optional[Tuple[str, int]]) -> None:
        if not result:
            return
        engine, limit = result
        asyncio.create_task(self._save_engine_limit(engine, limit))

    async def _save_engine_limit(self, engine: str, limit: int) -> None:
        try:
            await run_blocking(self.config.update_many,
                               {f"engine_limits.{engine}": limit})
        except Exception as exc:
            self.notify(f"Could not save {engine} concurrency: {exc}",
                        severity="error")
            return
        self.notify(f"{engine} concurrency set to {limit}.")

    def action_update_engines(self) -> None:
        if self._engine_update_running:
            self.notify("An engine update is already running.",
                        severity="information", title="Engine update")
            return
        if self._demo:
            self.notify("Engine updates are skipped in demo mode.",
                        severity="information", title="Engine update")
            return
        if self._has_active_downloads():
            self.notify(
                "Cannot update engines while downloads are active.",
                severity="warning", title="Engine update")
            return
        self._engine_update_running = True
        self._set_update_button_busy(True)
        self._set_engine_update_status("Updating: engines · checking…")
        self.notify("Updating download engines in the background — open Logs "
                    "(Ctrl+L) for details.", title="Engine update")
        asyncio.create_task(self._run_engine_update())

    def _set_engine_update_status(self, message: str) -> None:
        self._engine_update_status = message
        if self.is_mounted:
            asyncio.create_task(self._refresh_status())

    def _report_engine_update_progress(self, _name: str, message: str) -> None:
        try:
            self.call_from_thread(self._set_engine_update_status, message)
        except Exception:
            pass

    def _set_update_button_busy(self, busy: bool) -> None:
        try:
            button = self.query_one("#btn-engine-update", Button)
        except NoMatches:
            return
        button.disabled = busy
        button.label = "Updating…" if busy else "Update engines"

    async def _run_engine_update(self) -> None:
        try:
            results = await run_blocking(
                lambda: EngineUpdater(self.config).update_all(
                    on_progress=self._report_engine_update_progress))
        except Exception as exc:
            self.notify(f"Engine update failed: {exc}",
                        severity="error", title="Engine update")
            return
        finally:
            self._engine_update_running = False
            self._set_update_button_busy(False)
            self._set_engine_update_status("")
        failed = [name for name, ok in results.items() if not ok]
        succeeded = len(results) - len(failed)
        if failed:
            self.notify(
                f"Engine update finished: {succeeded}/{len(results)} engines OK; "
                f"failed: {', '.join(failed)}. See Logs (Ctrl+L) for details.",
                severity="warning", title="Engine update")
        else:
            self.notify(
                f"Engine update finished: all {len(results)} engines OK.",
                title="Engine update")

    def _settings_values(self) -> Dict[str, Any]:
        proxy = self.query_one("#set-proxy", Input).value
        return {
            "download_dir": self.query_one("#set-download-dir", Input).value.strip(),
            "concurrency": self.query_one("#set-concurrency", Input).value.strip(),
            "min_free": self.query_one("#set-min-free", Input).value.strip(),
            "proxy": "" if "•" in proxy else proxy.strip(),
            "private": self.query_one("#set-private", Checkbox).value,
            "notify": self.query_one("#set-notify", Checkbox).value,
            "notify_timeout": self.query_one("#set-notify-timeout", Input).value.strip(),
        }

    def _capture_settings_snapshot(self) -> None:
        self._settings_snapshot = self._settings_values()
        self._update_settings_dirty()

    def _update_settings_dirty(self) -> None:
        changed = self._settings_values() != self._settings_snapshot
        self.query_one("#settings-dirty", Static).update(
            "● Unsaved changes" if changed else "")
        self.query_one("#btn-save", Button).disabled = not changed
        self.query_one("#btn-settings-revert", Button).disabled = not changed

    def _revert_settings(self) -> None:
        if not self._settings_snapshot:
            return
        self.query_one("#set-download-dir", Input).value = str(
            self._settings_snapshot["download_dir"])
        self.query_one("#set-concurrency", Input).value = str(
            self._settings_snapshot["concurrency"])
        self.query_one("#set-min-free", Input).value = str(
            self._settings_snapshot["min_free"])
        self.query_one("#set-proxy", Input).value = (
            "••••••••" if self.config.get("network", "proxy", "") else "")
        self.query_one("#set-private", Checkbox).value = bool(
            self._settings_snapshot["private"])
        self.query_one("#set-notify", Checkbox).value = bool(
            self._settings_snapshot["notify"])
        self.query_one("#set-notify-timeout", Input).value = str(
            self._settings_snapshot["notify_timeout"])
        self._update_settings_dirty()

    async def _save_settings(self) -> None:
        download_dir = self.query_one("#set-download-dir", Input).value.strip()
        if not download_dir:
            self.notify("Download directory cannot be empty.", severity="warning")
            return
        try:
            concurrency = int(self.query_one("#set-concurrency", Input).value)
        except ValueError:
            self.notify("Concurrent downloads must be a number.", severity="warning")
            return
        if not 1 <= concurrency <= 16:
            self.notify("Concurrent downloads must be between 1 and 16.",
                        severity="warning")
            return
        try:
            min_free = int(self.query_one("#set-min-free", Input).value)
        except ValueError:
            self.notify("Minimum free space must be a number.", severity="warning")
            return
        if min_free < 0:
            self.notify("Minimum free space cannot be negative.", severity="warning")
            return
        try:
            notify_timeout = int(
                self.query_one("#set-notify-timeout", Input).value)
        except ValueError:
            self.notify("Notification duration must be a whole number of seconds.",
                        severity="warning")
            return
        if not 1 <= notify_timeout <= 60:
            self.notify("Notification duration must be between 1 and 60 seconds.",
                        severity="warning")
            return
        updates = {
            "general.download_dir": download_dir,
            "general.concurrent_downloads": concurrency,
            "general.min_free_space_mb": min_free,
            "network.allow_private_hosts": self.query_one("#set-private", Checkbox).value,
            "general.notifications": self.query_one("#set-notify", Checkbox).value,
            "general.play_sound": self.query_one("#set-notify", Checkbox).value,
            "general.notification_timeout": notify_timeout,
        }
        proxy = self.query_one("#set-proxy", Input).value
        if "•" not in proxy:
            updates["network.proxy"] = proxy.strip()
        try:
            await run_blocking(self.config.update_many, updates)
        except Exception as exc:
            self.notify(str(exc), severity="error")
            return
        self._capture_settings_snapshot()
        self.notify("Settings saved")

def run_tui(demo: bool = False) -> None:
    """Launch the TUI; ``demo`` shows fake cards and never touches downloads."""
    MultiDlTui(demo=demo).run()


if __name__ == "__main__":
    run_tui()
