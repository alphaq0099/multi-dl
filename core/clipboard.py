"""Clipboard auto-monitor, notification chimes, and failed-link recovery for MULTI_DOWNLOADER."""

import asyncio
import logging
import re
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Set

from core.storage import file_lock, atomic_text_write

logger = logging.getLogger(__name__)

# Universal URL matcher
URL_REGEX = re.compile(
    r"(?:https?://[^\s<>\"'()\[\]{}]+|tg://[^\s<>\"'()\[\]{}]+)",
    re.IGNORECASE,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
FAILED_LINKS_PATH = DATA_DIR / "failed_links.txt"
CLIPBOARD_HISTORY_PATH = DATA_DIR / "clipboard_history.txt"
HISTORY_MAX_URLS = 1000


def get_clipboard_text() -> Optional[str]:
    """Retrieve raw text from system clipboard without third-party dependencies."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.CloseClipboard.restype = wintypes.BOOL
            user32.GetClipboardData.argtypes = [wintypes.UINT]
            user32.GetClipboardData.restype = wintypes.HANDLE
            user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
            user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL

            CF_UNICODETEXT = 13

            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return None

            # Retry briefly if clipboard is locked by another window
            for _ in range(3):
                if user32.OpenClipboard(None):
                    break
                time.sleep(0.05)
            else:
                return None

            try:
                h_glb = user32.GetClipboardData(CF_UNICODETEXT)
                if not h_glb:
                    return None
                ptr = kernel32.GlobalLock(h_glb)
                if not ptr:
                    return None
                try:
                    return ctypes.c_wchar_p(ptr).value
                finally:
                    kernel32.GlobalUnlock(h_glb)
            finally:
                user32.CloseClipboard()
        except Exception:
            pass

    # Cross-platform fallback via tkinter or system commands
    try:
        import tkinter
        r = tkinter.Tk()
        r.withdraw()
        text = r.clipboard_get()
        r.destroy()
        return str(text) if text else None
    except Exception:
        pass

    return None


def play_chime() -> None:
    """Play a gentle audio notification chime."""
    if sys.platform == "win32":
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass
    else:
        # Fallback bell
        sys.stdout.write("\a")
        sys.stdout.flush()


def extract_urls(text: Optional[str]) -> List[str]:
    """Extract clean, valid URLs from raw text."""
    if not text:
        return []

    found = URL_REGEX.findall(text)
    clean_urls: List[str] = []
    seen: Set[str] = set()

    for url in found:
        # Strip trailing punctuation often copied accidentally with links
        u = url.rstrip(".,;:!?'\"")
        if u and u not in seen:
            seen.add(u)
            clean_urls.append(u)

    return clean_urls


def save_failed_urls(failed_urls: List[str]) -> None:
    """Append failed download URLs to data/failed_links.txt for recovery."""
    if not failed_urls:
        return
    try:
        FAILED_LINKS_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing = set(load_failed_urls())
        with open(FAILED_LINKS_PATH, "a", encoding="utf-8") as f:
            for url in failed_urls:
                clean = url.strip()
                if clean and clean not in existing:
                    f.write(f"{clean}\n")
                    existing.add(clean)
    except Exception:
        pass


def load_failed_urls() -> List[str]:
    """Load list of previously failed download URLs."""
    if not FAILED_LINKS_PATH.exists():
        return []
    try:
        with open(FAILED_LINKS_PATH, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip() and not line.startswith("#")]
    except Exception:
        return []


def clear_failed_urls() -> None:
    """Remove data/failed_links.txt once retried."""
    try:
        if FAILED_LINKS_PATH.exists():
            FAILED_LINKS_PATH.unlink()
    except Exception:
        pass


def append_clipboard_history(urls: List[str]) -> None:
    """Keep the most recent captured URLs in a bounded, ignored recovery file."""
    if not urls:
        return
    try:
        with file_lock(CLIPBOARD_HISTORY_PATH):
            entries = load_clipboard_history() + [url.strip() for url in urls if url.strip()]
            entries = entries[-HISTORY_MAX_URLS:]
            atomic_text_write(CLIPBOARD_HISTORY_PATH, '\n'.join(entries) + '\n')
    except Exception:
        pass


def load_clipboard_history() -> List[str]:
    """Load list of previously captured clipboard URLs."""
    if not CLIPBOARD_HISTORY_PATH.exists():
        return []
    try:
        with open(CLIPBOARD_HISTORY_PATH, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip() and not line.startswith("#")]
    except Exception:
        return []


def clear_clipboard_history() -> None:
    with file_lock(CLIPBOARD_HISTORY_PATH):
        CLIPBOARD_HISTORY_PATH.unlink(missing_ok=True)


class ClipboardWatcher:
    """Monitors system clipboard for new media URLs in real time."""

    def __init__(self, poll_interval: float = 0.5, play_sound: bool = True):
        self.poll_interval = poll_interval
        self.play_sound = play_sound
        self.seen_urls: Set[str] = set()
        self.last_raw_text: Optional[str] = None

        # Pre-seed with existing clipboard content so existing text is not re-downloaded immediately
        initial_text = get_clipboard_text()
        if initial_text:
            self.last_raw_text = initial_text
            for u in extract_urls(initial_text):
                self.seen_urls.add(u)

    def poll_new_urls(self) -> List[str]:
        """Poll clipboard once; returns newly detected URLs if text changed."""
        current_text = get_clipboard_text()
        if not current_text or current_text == self.last_raw_text:
            return []

        self.last_raw_text = current_text
        extracted = extract_urls(current_text)
        new_urls: List[str] = []

        for url in extracted:
            if url not in self.seen_urls:
                self.seen_urls.add(url)
                new_urls.append(url)

        if new_urls:
            append_clipboard_history(new_urls)
            if self.play_sound:
                play_chime()

        return new_urls


class ClipboardWatcherController:
    """Owns at most one clipboard polling loop and makes restart idempotent.

    The GUI previously started a new ``create_task`` on every toggle-on while an
    old loop could still be inside its sleep, which allowed two watchers to poll
    the same clipboard and enqueue duplicate URLs. This controller is the single
    owner of the loop task: ``start()`` refuses to run twice, ``stop()`` cancels
    and awaits the task, and ``cancel()`` is a non-blocking shutdown for window
    close.
    """

    def __init__(
        self,
        watcher_factory: Callable[[], "ClipboardWatcher"],
        on_urls: Callable[[List[str]], None],
        poll_interval: float = 0.4,
    ):
        self._watcher_factory = watcher_factory
        self._on_urls = on_urls
        self._poll_interval = max(0.05, poll_interval)
        self._task: Optional[asyncio.Task] = None
        self._stopping: Optional[asyncio.Future] = None
        self._closed = False

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> bool:
        """Start the single loop, waiting for any in-flight stop to finish first."""
        if self._stopping is not None:
            await asyncio.gather(self._stopping, return_exceptions=True)
        if self._closed or self.running:
            return False
        self._task = asyncio.create_task(self._loop())
        return True

    def cancel(self) -> None:
        """Cancel the loop without awaiting (safe for window/program shutdown)."""
        self._closed = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()

    async def shutdown(self, timeout: float = 2.0) -> None:
        """Permanently stop the watcher; later start() calls return False."""
        self._closed = True
        await self.stop(timeout)

    async def stop(self, timeout: float = 2.0) -> None:
        """Cancel and await the loop; start() waits for this to finish."""
        task = self._task
        if task is None:
            return
        task.cancel()
        stopper = asyncio.ensure_future(
            asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout)
        )
        self._stopping = stopper
        try:
            await stopper
        except asyncio.TimeoutError:
            logger.warning("Clipboard watcher did not stop within %.1fs", timeout)
        finally:
            if self._stopping is stopper:
                self._stopping = None
            if self._task is task and task.done():
                self._task = None

    async def _loop(self) -> None:
        watcher = self._watcher_factory()
        while True:
            try:
                new_urls = watcher.poll_new_urls()
                if new_urls:
                    self._on_urls(new_urls)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Clipboard watcher poll failed")
            await asyncio.sleep(self._poll_interval)
