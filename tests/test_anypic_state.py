"""AnyPic state-store regressions: WAL, busy timeout and stale-file skips."""

from anypic.downloader import StateStore


def test_state_store_uses_wal(tmp_path):
    store = StateStore(tmp_path / "state.sqlite")
    try:
        mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        timeout = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert int(timeout) >= 15000
    finally:
        store.close()


def test_state_store_drops_missing_files(tmp_path):
    store = StateStore(tmp_path / "state.sqlite")
    try:
        missing = tmp_path / "gone.jpg"
        store.record("https://page.example", "https://cdn.example/gone.jpg",
                     "abc", str(missing), 10, 10, 100)
        assert store.get_by_url("https://cdn.example/gone.jpg") is not None
        assert store.get_existing("https://cdn.example/gone.jpg") is None
        assert store.get_by_url("https://cdn.example/gone.jpg") is None

        present = tmp_path / "ok.jpg"
        present.write_bytes(b"x")
        store.record("https://page.example", "https://cdn.example/ok.jpg",
                     "def", str(present), 10, 10, 100)
        assert store.get_existing("https://cdn.example/ok.jpg") is not None
    finally:
        store.close()
