"""Regression tests for the downloader's naming/dedup plumbing.

Run:  python tests/test_downloader.py
"""
from __future__ import annotations

import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anypic.downloader import Downloader, _domain_dir

_SANITIZE_CHECK_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class _NullStore:
    def get_by_url(self, url):
        return None

    def get_by_md5(self, md5):
        return None

    def record(self, *a, **k):
        pass


def make_dl(tmp: Path) -> Downloader:
    from anypic.config import Config

    cfg = Config({"output_dir": str(tmp), "data_dir": str(tmp), "dedup": False,
                  "max_bytes": 1 << 20}, tmp)
    return Downloader(cfg, fetcher=None, state=_NullStore())  # type: ignore[arg-type]


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory(prefix="anypic-test-") as td:
        tmp = Path(td)
        dl = make_dl(tmp)

        # 1) same basename requested twice must yield two distinct paths (and return!)
        d = tmp / "site.com"
        d.mkdir(parents=True)
        first = dl._unique_path(d, "photo.jpg")
        second = dl._unique_path(d, "photo.jpg")
        if first == second:
            failures.append(f"unique_path collision: {first} == {second}")

        # 2) an existing file on disk must also be avoided
        (d / "photo-1.jpg").write_bytes(b"x")
        third = dl._unique_path(d, "photo.jpg")
        if third.name in ("photo.jpg", "photo-1.jpg"):
            failures.append(f"unique_path ignored existing file: {third}")

        # 3) concurrent hammering with the same name — must terminate quickly
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=8) as pool:
            paths = list(pool.map(lambda _: dl._unique_path(d, "same.jpg"), range(64)))
        elapsed = time.monotonic() - start
        if len({p.name for p in paths}) != 64:
            failures.append(f"concurrent unique_path produced duplicates in {elapsed:.1f}s")
        if elapsed > 5:
            failures.append(f"concurrent unique_path took {elapsed:.1f}s (deadlock?)")

        # 4) filename sanitization keeps extensions honest
        name = dl._filename("https://x.com/a<b>c:d?e.jpg", "jpg")
        if "<" in name or "?" in name:
            failures.append(f"filename not sanitized: {name}")
        if dl._filename("https://x.com/noext", "PNG") != "noext.png":
            failures.append("noext name should gain the probed extension")

        # 5) domain dir strips www. and sanitizes
        if _domain_dir("https://www.Example.com/x") != "example.com":
            failures.append("domain dir mishandles www/case")

        # 6) page slugs: last path segment, sanitized; root URLs get a timestamp
        from anypic.downloader import _page_slug
        if _page_slug("https://telegra.ph/sample-photo-collection-09-10") != "sample-photo-collection-09-10":
            failures.append(f"page slug wrong: {_page_slug('https://telegra.ph/sample-photo-collection-09-10')}")
        if _page_slug("https://x.com/blog/My Post?utm=1") != "My Post":
            failures.append(f"page slug should ignore query: {_page_slug('https://x.com/blog/My Post?utm=1')}")
        root_slug = _page_slug("https://example.com/")
        if not root_slug or _SANITIZE_CHECK_RE.search(root_slug):
            failures.append(f"root-URL slug invalid: {root_slug!r}")

        # 7) same filename in two different page subdirs must NOT collide
        d1 = tmp / "dom.com" / "page-a"
        d2 = tmp / "dom.com" / "page-b"
        d1.mkdir(parents=True)
        d2.mkdir(parents=True)
        pa = dl._unique_path(d1, "x.jpg")
        pb = dl._unique_path(d2, "x.jpg")
        if pa.name != "x.jpg" or pb.name != "x.jpg":
            failures.append(f"cross-subdir false collision: {pa.name} / {pb.name}")

    if failures:
        print(f"\n{len(failures)} FAILURE(S):\n")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("All downloader checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def test_anypic_downloader_suite():
    """AnyPic naming/dedup/slugs suite (ported from the standalone repo)."""
    assert main() == 0

def test_download_many_exits_early_when_cancelled(tmp_path):
    import threading

    from anypic.models import ProbeInfo

    dl = make_dl(tmp_path)
    dl.cancel_event = threading.Event()
    dl.cancel_event.set()

    probes = [ProbeInfo(url="https://example.com/a.jpg")]
    assert dl.download_many("https://example.com/page", probes) == []


def test_download_file_removes_partial_file_when_cancelled_mid_chunk(tmp_path):
    import threading

    from types import SimpleNamespace

    from anypic.httpclient import Fetcher, FetchError

    cancel = threading.Event()

    class FakeResponse:
        status_code = 200

        def iter_content(self, size):
            yield b"first"
            cancel.set()  # cancellation arrives after the first chunk is written
            yield b"second"

        def close(self):
            pass

    fetcher = Fetcher.__new__(Fetcher)
    fetcher.cfg = SimpleNamespace(max_bytes=1024)
    fetcher.get = lambda *a, **k: FakeResponse()

    dest = tmp_path / "a.jpg"
    with pytest.raises(FetchError, match="cancelled"):
        fetcher.download_file("https://example.com/a.jpg", dest, cancel_event=cancel)
    assert not dest.exists()
    assert not (tmp_path / "a.jpg.part").exists()


def test_fetcher_get_honours_cancel_before_network():
    import threading

    from anypic.httpclient import Fetcher, FetchError

    fetcher = Fetcher.__new__(Fetcher)
    fetcher.cancel_event = threading.Event()
    fetcher.cancel_event.set()

    with pytest.raises(FetchError, match="cancelled"):
        fetcher.get("https://example.com/a.jpg")

def test_resolve_groups_does_not_submit_when_cancelled():
    import threading
    from types import SimpleNamespace

    from anypic.models import ImageCandidate
    from anypic.pipeline import _resolve_groups

    cancel = threading.Event()
    cancel.set()

    class Resolver:
        def __init__(self):
            self.fetcher = SimpleNamespace(cancel_event=cancel)
            self.calls = []

        def resolve_group(self, key, cands, referer):
            self.calls.append(key)
            return None

    resolver = Resolver()
    groups = {"a": [ImageCandidate(url="https://example.com/a.jpg")]}
    assert _resolve_groups(groups, resolver, "https://example.com", workers=2) == []
    assert resolver.calls == []


def test_resolver_probe_uses_ranged_headers_without_head(tmp_path):
    import io
    from PIL import Image
    from anypic.config import Config
    from anypic.resolver import Resolver

    buf = io.BytesIO()
    Image.new("RGB", (900, 700), (10, 20, 30)).save(buf, format="JPEG")
    body = buf.getvalue()

    class ProbeFetcher:
        cancel_event = None

        def __init__(self):
            self.heads = 0

        def fetch_probe(self, url, referer=None, max_bytes=131072):
            return body, {
                "content-type": "image/jpeg",
                "content-range": f"bytes 0-{len(body) - 1}/1234567",
            }, 206

        def head(self, *args, **kwargs):
            self.heads += 1
            raise AssertionError("HEAD must not be used for image probes")

    fetcher = ProbeFetcher()
    info = Resolver(Config({}, tmp_path), fetcher).probe("https://cdn.example/pic.jpg")
    assert info.ok is True
    assert (info.width, info.height) == (900, 700)
    assert info.content_type == "image/jpeg"
    assert info.length == 1234567
    assert fetcher.heads == 0


def test_download_file_removes_partial_file_on_transport_error(tmp_path):
    from types import SimpleNamespace

    from anypic.httpclient import Fetcher

    class FakeResponse:
        status_code = 200

        def iter_content(self, size):
            yield b"first"
            raise RuntimeError("connection reset")

        def close(self):
            pass

    fetcher = Fetcher.__new__(Fetcher)
    fetcher.cfg = SimpleNamespace(max_bytes=1024)
    fetcher.get = lambda *a, **k: FakeResponse()

    with pytest.raises(RuntimeError, match="connection reset"):
        fetcher.download_file("https://example.com/a.jpg", tmp_path / "a.jpg")
    assert not (tmp_path / "a.jpg.part").exists()
