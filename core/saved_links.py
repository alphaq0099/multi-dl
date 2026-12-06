"""Named link lists saved for later ("Save for later" / "Load Save")."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from core.storage import atomic_text_write, file_lock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAVES_DIR = PROJECT_ROOT / "data" / "saves"


@dataclass(frozen=True)
class SaveInfo:
    name: str
    path: Path
    count: int
    modified: float


def _directory(directory: Optional[Path]) -> Path:
    return Path(directory) if directory is not None else SAVES_DIR


def sanitize_name(name: str) -> str:
    """Return a safe ``*.txt`` file name, raising ValueError when empty/invalid."""
    clean = (name or "").strip()
    if clean.lower().endswith(".txt"):
        clean = clean[:-4]
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", clean).strip().strip(".")
    if not clean or clean in (".", ".."):
        raise ValueError("Enter a file name.")
    return clean[:80] + ".txt"


def _path_for(name: str, directory: Optional[Path]) -> Path:
    return _directory(directory) / sanitize_name(name)


def list_saves(directory: Optional[Path] = None) -> List[SaveInfo]:
    root = _directory(directory)
    if not root.exists():
        return []
    saves: List[SaveInfo] = []
    for path in sorted(root.glob("*.txt"), key=lambda p: p.name.lower()):
        try:
            count = sum(1 for line in path.read_text(encoding="utf-8").splitlines()
                        if line.strip())
            modified = path.stat().st_mtime
        except OSError:
            continue
        saves.append(SaveInfo(path.stem, path, count, modified))
    return saves


def read_save(name: str, directory: Optional[Path] = None) -> List[str]:
    path = _path_for(name, directory)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def append_save(name: str, urls: List[str], directory: Optional[Path] = None) -> Tuple[int, int]:
    """Append links to a save file, skipping duplicates and blanks.

    Returns ``(added, skipped)``. Existing files are append-only; the file is
    created when it does not exist yet.
    """
    path = _path_for(name, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        existing = read_save(name, directory)
        seen = set(existing)
        added = 0
        skipped = 0
        for url in urls:
            candidate = str(url).strip()
            if not candidate or candidate in seen:
                skipped += 1
                continue
            seen.add(candidate)
            existing.append(candidate)
            added += 1
        if added:
            atomic_text_write(path, "\n".join(existing) + "\n")
    return added, skipped
