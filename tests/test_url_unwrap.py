"""Media-redirect URL unwrapping (e.g. reddit.com/media?url=...)."""

from core.queue_manager import QueueManager
from core.url_guard import check_url
from core.url_unwrap import unwrap_media_url


def test_reddit_media_url_is_unwrapped():
    outer = "https://www.reddit.com/media?url=https%3A%2F%2Fi.redd.it%2Fcbzbq2droj4i1.jpeg"
    assert unwrap_media_url(outer) == "https://i.redd.it/cbzbq2droj4i1.jpeg"


def test_non_redirect_reddit_urls_are_untouched():
    for url in (
        "https://www.reddit.com/r/pics/comments/abc/title/",
        "https://reddit.com/media",           # no target parameter
        "https://i.redd.it/image.jpeg",
        "https://example.com/media?url=https://i.redd.it/a.jpg",  # host not in map
    ):
        assert unwrap_media_url(url) == url


def test_unwrapped_target_must_still_pass_the_guard():
    outer = "https://www.reddit.com/media?url=http%3A%2F%2F127.0.0.1%2Fsecret"
    inner = unwrap_media_url(outer)
    assert inner == "http://127.0.0.1/secret"
    assert check_url(inner).ok is False


def test_queue_stores_the_unwrapped_url(tmp_path):
    queue = QueueManager(tmp_path / "queue.json")
    outer = "https://www.reddit.com/media?url=https%3A%2F%2Fi.redd.it%2Fcbzbq2droj4i1.jpeg"
    item = queue.add(outer)
    assert item is not None
    assert item.url == "https://i.redd.it/cbzbq2droj4i1.jpeg"
