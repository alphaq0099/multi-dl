"""URL ingestion guard: scheme allowlist + private/loopback blocking."""

import pytest

from core.queue_manager import QueueManager
from core.url_guard import check_url


@pytest.mark.parametrize("url", [
    "https://example.com/a.mp4",
    "http://8.8.8.8/file",
    "tg://resolve?domain=channel",
])
def test_allowed_urls(url):
    assert check_url(url).ok


@pytest.mark.parametrize("url,reason", [
    ("file:///etc/passwd", "scheme"),
    ("ftp://example.com/x", "scheme"),
    ("javascript:alert(1)", "scheme"),
    ("https://", "no host"),
])
def test_rejected_schemes_and_missing_host(url, reason):
    result = check_url(url)
    assert result.ok is False
    assert reason in result.reason


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin",
    "http://10.0.0.5/x",
    "http://172.16.0.1/x",
    "http://192.168.1.10/x",
    "http://169.254.169.254/latest/meta-data",
    "http://0.0.0.0/x",
    "http://[::1]/x",
    "http://[fe80::1]/x",
    "http://localhost:8080/x",
    "http://printer.local/x",
])
def test_private_and_local_hosts_are_blocked(url):
    assert check_url(url).ok is False


def test_allow_private_hosts_opt_in():
    assert check_url("http://127.0.0.1/admin", allow_private=False).ok is False
    assert check_url("http://127.0.0.1/admin", allow_private=True).ok is True
    assert check_url("http://localhost/x", allow_private=True).ok is True


def test_queue_add_batch_skips_unsafe_urls(tmp_path):
    queue = QueueManager(tmp_path / "queue.json")
    added = queue.add_batch([
        "https://example.com/ok",
        "http://127.0.0.1/metadata",
        "file:///etc/passwd",
    ])
    assert [item.url for item in added] == ["https://example.com/ok"]
    assert [item.url for item in queue.list_all()] == ["https://example.com/ok"]
    assert queue.add("http://localhost/x") is None


def test_queue_allow_private_opt_in(tmp_path):
    queue = QueueManager(tmp_path / "queue.json")
    item = queue.add("http://127.0.0.1/download", allow_private=True)
    assert item is not None
    assert queue.get_item(item.id).url == "http://127.0.0.1/download"
