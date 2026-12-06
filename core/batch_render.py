"""Shared dual-line batch progress tracker for multi-file engine downloads.

TeraBox and Telegram previously carried two byte-identical ~150-line renderers
(differing only in the batch accent color). This base class owns the layout,
width budgeting, and TTY redraw logic; engines subclass it to set ``BATCH_COLOR``
and state-update methods.
"""

from __future__ import annotations

import shutil
import sys
from typing import Dict, Optional

from core.formatting import format_bytes
from core.terminal import Style, str_width, truncate_to_width

class DualLineBatchTracker:
    """Two-row in-place progress display: batch summary on top, active file below."""

    BATCH_COLOR = Style.MAGENTA

    def __init__(self, total_files: int, total_batch_bytes: int = 0):
        self.total_files: int = total_files
        self.completed_count: int = 0
        self.skipped_count: int = 0
        self.total_batch_bytes: int = total_batch_bytes
        self._file_bytes: Dict[str, int] = {}

        self.current_filename: str = ""
        self.current_downloaded: int = 0
        self.current_total: Optional[int] = None
        self.current_speed: Optional[float] = None
        self.current_eta: Optional[int] = None

        self._lines_printed: int = 0
        self._is_tty: bool = sys.stdout.isatty() if hasattr(sys.stdout, "isatty") else True

    @staticmethod
    def _visible_len(s: str) -> int:
        """Visible column width, ignoring ANSI codes and accounting for wide glyphs."""
        return str_width(s)

    def update_file(
        self,
        filename: str,
        downloaded: int,
        total: Optional[int],
        speed: Optional[float],
        eta: Optional[int],
    ) -> None:
        self.current_filename = filename
        self.current_downloaded = downloaded
        self.current_total = total
        self.current_speed = speed
        self.current_eta = eta
        self._file_bytes[filename] = downloaded
        self._render()

    def finish_file(self, filename: str, final_size: int, skipped: bool = False) -> None:
        self.completed_count += 1
        if skipped:
            self.skipped_count += 1
        self._file_bytes[filename] = final_size
        self._render()

    def finish(self) -> None:
        self._render(done=True)

    def _render(self, done: bool = False) -> None:
        term_width = shutil.get_terminal_size((80, 24)).columns
        max_width = max(40, term_width - 2)
        bar_w = 8 if max_width < 75 else 16

        # --- Line 1: Batch Progress ---
        if self.total_files > 0:
            batch_pct = (self.completed_count / self.total_files) * 100.0
            batch_pct_text = f"{batch_pct:5.1f}%"
            batch_bar = Style.progress_bar(batch_pct, width=bar_w)
            batch_count = f"{self.completed_count}/{self.total_files} files"
        else:
            batch_pct = None
            batch_pct_text = "  --% "
            batch_bar = Style.progress_bar(None, width=bar_w)
            batch_count = f"{self.completed_count} files"

        current_total_bytes = sum(self._file_bytes.values())
        if current_total_bytes > 0:
            size_color = Style.GREEN if (batch_pct is not None and batch_pct >= 100.0) else Style.WHITE
            size_str = f" {Style.dim('•')} {size_color}{format_bytes(current_total_bytes)}{Style.RESET}"
        else:
            size_str = ""

        batch_color = Style.GREEN if (batch_pct is not None and batch_pct >= 100.0) else self.BATCH_COLOR
        tag_batch = Style.tag("🖼️", "BATCH", batch_color)
        pct_color = Style.GREEN if (batch_pct is not None and batch_pct >= 100.0) else Style.CYAN
        skip_notice = f" {Style.dim(f'[{self.skipped_count} skipped]')}" if self.skipped_count else ""

        base_line1 = f"{tag_batch} {batch_bar} {Style.white(batch_count)}"
        pct_part = f" {Style.dim('(')}{pct_color}{batch_pct_text}{Style.RESET}{Style.dim(')')}"

        line1 = f"{base_line1}{size_str}{pct_part}{skip_notice}"
        if self._visible_len(line1) > max_width:
            line1 = f"{base_line1}{size_str}{pct_part}"
            if self._visible_len(line1) > max_width:
                line1 = f"{base_line1}{pct_part}"

        # --- Line 2: Active File Progress ---
        if self.current_total and self.current_total > 0:
            file_pct = (self.current_downloaded / self.current_total) * 100.0
            file_pct_text = f"{file_pct:5.1f}%"
            file_bar = Style.progress_bar(file_pct, width=bar_w)
            file_sizes = f"{format_bytes(self.current_downloaded)} / {format_bytes(self.current_total)}"
        else:
            file_pct = None
            file_pct_text = "  --% "
            file_bar = Style.progress_bar(None, width=bar_w)
            file_sizes = f"{format_bytes(self.current_downloaded)} / ??"

        file_color = Style.GREEN if (file_pct is not None and file_pct >= 100.0) else Style.CYAN
        tag_file = Style.tag("📥", file_pct_text, file_color)
        speed_str = f"{format_bytes(int(self.current_speed))}/s" if self.current_speed else "--/s"
        speed_part = f" {Style.dim('@')} {Style.speed(speed_str)}"

        eta_part = ""
        if self.current_eta and self.current_eta > 0 and (file_pct is None or file_pct < 100.0):
            eta_m, eta_s = divmod(int(self.current_eta), 60)
            eta_part = f" {Style.dim('ETA')} {Style.yellow(f'{eta_m:02d}:{eta_s:02d}')}"

        prefix = f"{tag_file} {file_bar} {Style.white(file_sizes)}{speed_part}"
        prefix_vis = self._visible_len(prefix)

        if eta_part and (prefix_vis + self._visible_len(eta_part) + 12 <= max_width):
            prefix += eta_part
            prefix_vis = self._visible_len(prefix)

        fname = self.current_filename or "..."
        avail_fname = max_width - prefix_vis - 3
        if avail_fname >= 6:
            if str_width(fname) > avail_fname:
                fname_display = truncate_to_width(fname, avail_fname)
            else:
                fname_display = fname
            fname_part = f" {Style.dim('[')}{Style.white(fname_display)}{Style.dim(']')}"
            line2 = f"{prefix}{fname_part}"
        else:
            line2 = prefix

        if self._is_tty:
            if self._lines_printed == 0:
                sys.stdout.write(f"\r\033[K{line1}\n\r\033[K{line2}")
                self._lines_printed = 2
            else:
                sys.stdout.write(f"\033[A\r\033[K{line1}\n\r\033[K{line2}")

            if done:
                sys.stdout.write("\n")
                self._lines_printed = 0
            sys.stdout.flush()
        else:
            if done:
                sys.stdout.write(f"{line1}\n")
                sys.stdout.flush()
