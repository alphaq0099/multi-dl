"""
SQLite-based unified archive manager.
Stores and tracks downloaded media across all backends to prevent duplicates.
"""

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone
import uuid
from contextlib import contextmanager
from dataclasses import asdict
import logging
from core.storage import atomic_json_write

from core.models import ArchiveEntry, MediaType
from core.exceptions import ArchiveDuplicateError
from core.media import detect_media_type

logger = logging.getLogger(__name__)


class ArchiveManager:
    """Manages cross-backend deduplication and download history in SQLite."""

    def __init__(self, db_path: Path):
        p = Path(db_path)
        if not p.is_absolute():
            project_root = Path(__file__).resolve().parent.parent
            p = project_root / p
        self.db_path = p
        self._wal_warning_emitted = False
        self._init_db()
        self.retry_pending()

    def defer_entry(self, entry):
        """Keep a recoverable record if SQLite is temporarily unavailable."""
        data = asdict(entry)
        data['media_type'] = entry.media_type.value
        data['downloaded_at'] = entry.downloaded_at.isoformat()
        atomic_json_write(self.db_path.parent / 'pending_archive' / f'{uuid.uuid4()}.json', data)

    def retry_pending(self):
        folder = self.db_path.parent / 'pending_archive'
        for path in folder.glob('*.json'):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                data['media_type'] = MediaType(data['media_type'])
                data['downloaded_at'] = datetime.fromisoformat(data['downloaded_at'])
                entry = ArchiveEntry(**data)
                self.add_entry(entry)
                self.add_file_entries(entry)
                path.unlink()
            except (OSError, ValueError, TypeError, sqlite3.Error, ArchiveDuplicateError):
                logging.getLogger(__name__).warning('A pending download-history record could not be restored; it has been preserved.')

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            # busy_timeout first so the WAL switch itself can wait under contention.
            conn.execute("PRAGMA busy_timeout=15000")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError as exc:
                # Read-only or WAL-incompatible storage still supports reads. Log
                # once per manager; this runs for every query otherwise.
                if not self._wal_warning_emitted:
                    self._wal_warning_emitted = True
                    logger.warning("Archive at %s stays in its current journal mode: %s", self.db_path, exc)
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Create tables and indexes if they do not exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS downloads (
                    id              TEXT PRIMARY KEY,
                    url             TEXT NOT NULL,
                    file_path       TEXT NOT NULL,
                    file_name       TEXT NOT NULL,
                    file_hash       TEXT,
                    file_size       INTEGER,
                    backend         TEXT NOT NULL,
                    source_site     TEXT,
                    media_type      TEXT DEFAULT 'unknown',
                    metadata_json   TEXT,
                    downloaded_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(url, backend)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_file_hash ON downloads(file_hash);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_backend ON downloads(backend);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_site ON downloads(source_site);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_downloaded_at ON downloads(downloaded_at);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS download_files (
                    id              TEXT PRIMARY KEY,
                    entry_id        TEXT,
                    parent_url      TEXT NOT NULL,
                    url             TEXT,
                    backend         TEXT NOT NULL,
                    file_path       TEXT NOT NULL,
                    file_name       TEXT NOT NULL,
                    file_hash       TEXT,
                    file_size       INTEGER,
                    media_type      TEXT DEFAULT 'unknown',
                    metadata_json   TEXT,
                    downloaded_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(file_path, backend)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_parent ON download_files(parent_url);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_backend ON download_files(backend);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_name ON download_files(file_name);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_downloaded ON download_files(downloaded_at);")
            conn.commit()

    @staticmethod
    def calculate_file_hash(file_path: Path, chunk_size: int = 65536) -> Optional[str]:
        """Calculates SHA-256 hash of a downloaded file."""
        if not file_path.exists() or not file_path.is_file():
            return None
        sha256 = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                sha256.update(chunk)
        return sha256.hexdigest()

    def is_url_downloaded(self, url: str, backend: Optional[str] = None) -> bool:
        """Checks if a URL has already been recorded in the archive."""
        with self._get_connection() as conn:
            if backend:
                cursor = conn.execute(
                    "SELECT 1 FROM downloads WHERE url = ? AND backend = ? LIMIT 1",
                    (url, backend)
                )
            else:
                cursor = conn.execute(
                    "SELECT 1 FROM downloads WHERE url = ? LIMIT 1",
                    (url,)
                )
            return cursor.fetchone() is not None

    def get_by_hash(self, file_hash: str) -> Optional[ArchiveEntry]:
        """Look up an existing archive entry by its file hash."""
        if not file_hash:
            return None
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM downloads WHERE file_hash = ? LIMIT 1",
                (file_hash,)
            )
            row = cursor.fetchone()
            if row:
                return self._row_to_entry(row)
        return None

    def get_by_url(self, url: str, backend: Optional[str] = None) -> Optional[ArchiveEntry]:
        """Look up an existing archive entry by URL and optional backend."""
        with self._get_connection() as conn:
            if backend:
                cursor = conn.execute(
                    "SELECT * FROM downloads WHERE url = ? AND backend = ? LIMIT 1",
                    (url, backend)
                )
            else:
                cursor = conn.execute(
                    "SELECT * FROM downloads WHERE url = ? ORDER BY downloaded_at DESC LIMIT 1",
                    (url,)
                )
            row = cursor.fetchone()
            if row:
                return self._row_to_entry(row)
        return None

    def add_entry(self, entry: ArchiveEntry, upsert: bool = True) -> None:
        """Saves a new download record to the archive with optional upsert."""
        with self._get_connection() as conn:
            try:
                if upsert:
                    conn.execute(
                        """
                        INSERT INTO downloads (
                            id, url, file_path, file_name, file_hash, file_size,
                            backend, source_site, media_type, metadata_json, downloaded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(url, backend) DO UPDATE SET
                            file_path = excluded.file_path,
                            file_name = excluded.file_name,
                            file_hash = excluded.file_hash,
                            file_size = excluded.file_size,
                            source_site = excluded.source_site,
                            media_type = excluded.media_type,
                            metadata_json = excluded.metadata_json,
                            downloaded_at = excluded.downloaded_at
                        """,
                        (
                            entry.id or str(uuid.uuid4()),
                            entry.url,
                            entry.file_path,
                            entry.file_name,
                            entry.file_hash,
                            entry.file_size,
                            entry.backend,
                            entry.source_site,
                            entry.media_type.value if hasattr(entry.media_type, "value") else str(entry.media_type),
                            json.dumps(entry.metadata or {}),
                            entry.downloaded_at.isoformat() if entry.downloaded_at else datetime.now(timezone.utc).isoformat(),
                        )
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO downloads (
                            id, url, file_path, file_name, file_hash, file_size,
                            backend, source_site, media_type, metadata_json, downloaded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            entry.id or str(uuid.uuid4()),
                            entry.url,
                            entry.file_path,
                            entry.file_name,
                            entry.file_hash,
                            entry.file_size,
                            entry.backend,
                            entry.source_site,
                            entry.media_type.value if hasattr(entry.media_type, "value") else str(entry.media_type),
                            json.dumps(entry.metadata or {}),
                            entry.downloaded_at.isoformat() if entry.downloaded_at else datetime.now(timezone.utc).isoformat(),
                        )
                    )
                conn.commit()
            except sqlite3.IntegrityError as e:
                raise ArchiveDuplicateError(f"Entry already exists in archive: {e}")

    def add_file_entries(self, entry: ArchiveEntry) -> int:
        """Record child rows for a container/multi-file page.

        The page-level ``downloads`` row stays the dedup key; these rows make
        individual files searchable (`archive --files`) without changing the
        existing one-row-per-page behavior.
        """
        files = (entry.metadata or {}).get("downloaded_files") or []
        urls = (entry.metadata or {}).get("downloaded_file_urls") or []
        if not files:
            return 0
        rows = []
        for index, raw in enumerate(files):
            path = Path(str(raw))
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            rows.append((
                str(uuid.uuid4()),
                entry.id,
                entry.url,
                urls[index] if index < len(urls) else None,
                entry.backend,
                str(path.resolve()),
                path.name,
                None,
                size,
                detect_media_type(path.name).value,
                None,
                entry.downloaded_at.isoformat() if entry.downloaded_at else datetime.now(timezone.utc).isoformat(),
            ))
        if not rows:
            return 0
        with self._get_connection() as conn:
            for row in rows:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO download_files (
                        id, entry_id, parent_url, url, backend, file_path,
                        file_name, file_hash, file_size, media_type,
                        metadata_json, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    row,
                )
            conn.commit()
        return len(rows)

    def list_files(self, parent_url: Optional[str] = None, limit: int = 50,
                   backend: Optional[str] = None) -> List[Dict[str, object]]:
        """List child file rows, newest first, optionally filtered by page URL."""
        with self._get_connection() as conn:
            sql = "SELECT * FROM download_files"
            clauses, params = [], []
            if parent_url:
                clauses.append("parent_url = ?")
                params.append(parent_url)
            if backend:
                clauses.append("backend = ?")
                params.append(backend)
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY downloaded_at DESC LIMIT ?"
            params.append(int(limit))
            cursor = conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

    def delete_by_url(self, url: str, backend: Optional[str] = None) -> bool:
        """Deletes a download record by URL. Returns True if a record was removed."""
        with self._get_connection() as conn:
            if backend:
                cursor = conn.execute(
                    "DELETE FROM downloads WHERE url = ? AND backend = ?",
                    (url, backend)
                )
                conn.execute(
                    "DELETE FROM download_files WHERE parent_url = ? AND backend = ?",
                    (url, backend)
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM downloads WHERE url = ?",
                    (url,)
                )
                conn.execute(
                    "DELETE FROM download_files WHERE parent_url = ?",
                    (url,)
                )
            conn.commit()
            return cursor.rowcount > 0

    def delete_by_id(self, entry_id: str) -> bool:
        """Deletes a download record by its unique ID. Returns True if removed."""
        with self._get_connection() as conn:
            cursor = conn.execute("DELETE FROM downloads WHERE id = ?", (entry_id,))
            conn.execute("DELETE FROM download_files WHERE entry_id = ?", (entry_id,))
            conn.commit()
            return cursor.rowcount > 0

    def list_recent(self, limit: int = 50, backend: Optional[str] = None) -> List[ArchiveEntry]:
        """Returns the most recent download records from the archive."""
        with self._get_connection() as conn:
            if backend:
                cursor = conn.execute(
                    "SELECT * FROM downloads WHERE backend = ? ORDER BY downloaded_at DESC LIMIT ?",
                    (backend, limit)
                )
            else:
                cursor = conn.execute(
                    "SELECT * FROM downloads ORDER BY downloaded_at DESC LIMIT ?",
                    (limit,)
                )
            return [self._row_to_entry(row) for row in cursor.fetchall()]

    def clear_archive(self) -> int:
        """Removes all download records from the archive. Returns count deleted."""
        with self._get_connection() as conn:
            cursor = conn.execute("DELETE FROM downloads")
            conn.execute("DELETE FROM download_files")
            conn.commit()
            return cursor.rowcount

    def search(self, query: str, backend: Optional[str] = None,
               limit: Optional[int] = None) -> List[ArchiveEntry]:
        """Search downloads by filename or URL, newest first."""
        with self._get_connection() as conn:
            wildcard = f"%{query}%"
            sql = "SELECT * FROM downloads WHERE (file_name LIKE ? OR url LIKE ?)"
            params = [wildcard, wildcard]
            if backend:
                sql += " AND backend = ?"
                params.append(backend)
            sql += " ORDER BY downloaded_at DESC"
            if limit is not None:
                sql += " LIMIT ?"
                params.append(int(limit))
            cursor = conn.execute(sql, params)
            return [self._row_to_entry(row) for row in cursor.fetchall()]

    def get_stats(self) -> Dict[str, Any]:
        """Returns summary metrics (total files, size, count per backend)."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT 
                    COUNT(*) as total_downloads,
                    COALESCE(SUM(file_size), 0) as total_bytes,
                    backend,
                    COUNT(backend) as count_by_backend
                FROM downloads
                GROUP BY backend
            """)
            rows = cursor.fetchall()
            stats: Dict[str, Any] = {"by_backend": {}, "total_count": 0, "total_bytes": 0}
            for row in rows:
                stats["by_backend"][row["backend"]] = row["count_by_backend"]
                stats["total_count"] += row["count_by_backend"]
                stats["total_bytes"] += row["total_bytes"]
            file_row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(file_size), 0) AS b FROM download_files"
            ).fetchone()
            stats["file_count"] = int(file_row["n"] or 0)
            stats["file_bytes"] = int(file_row["b"] or 0)
            return stats

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> ArchiveEntry:
        return ArchiveEntry(
            id=row["id"],
            url=row["url"],
            file_path=row["file_path"],
            file_name=row["file_name"],
            file_hash=row["file_hash"],
            file_size=row["file_size"],
            backend=row["backend"],
            source_site=row["source_site"],
            media_type=MediaType(row["media_type"]) if row["media_type"] in [m.value for m in MediaType] else MediaType.UNKNOWN,
            metadata=json.loads(row["metadata_json"]) if row["metadata_json"] else {},
            downloaded_at=datetime.fromisoformat(row["downloaded_at"]) if row["downloaded_at"] else datetime.now(timezone.utc)
        )
