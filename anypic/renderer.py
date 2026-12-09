"""Tier 3: render the page in headless Chromium and harvest images.

Used only when the static engine found nothing usable or was blocked.
Beyond DOM harvesting (which sees lazy-loaded ``currentSrc`` after
scrolling), every network response with an ``image/*`` content type is
captured — this catches images pulled in via JSON APIs that never appear
in the HTML at all.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
import threading
import time
from typing import Any

from .config import Config
from .models import ImageCandidate

log = logging.getLogger("anypic.render")

_LAUNCH_LOCK = threading.Lock()
_LAUNCH_STATE: dict[str, Any] = {"resolved": False, "channel": None, "error": None}
_UNSET = object()


class BrowserUnavailable(RuntimeError):
    """No usable Playwright browser (system channel or bundled Chromium)."""

_DOM_HARVEST_JS = """
() => {
  const out = [];
  const push = (src, kind, w, h) => {
    if (!src) return;
    out.push({src: String(src), kind, w: w || 0, h: h || 0});
  };
  for (const img of document.images) {
    push(img.currentSrc || img.src, 'img', img.naturalWidth, img.naturalHeight);
    if (img.srcset) push(img.srcset, 'srcset', 0, 0);
    for (const attr of ['data-src','data-original','data-lazy-src','data-full',
                        'data-large-file','data-actualsrc','data-zoom-image',
                        'data-srcset','data-image','data-big','data-hi-res-src']) {
      const v = img.getAttribute(attr);
      if (v) push(v, 'data', 0, 0);
    }
  }
  for (const a of document.links) {
    if (/\\.(jpe?g|png|webp|gif|avif|bmp)(\\?|$)/i.test(a.href)) push(a.href, 'anchor', 0, 0);
  }
  for (const el of document.querySelectorAll('[style*="url("]')) {
    const m = (el.getAttribute('style') || '').match(/url\\((['"]?)(.*?)\\1\\)/);
    if (m) push(m[2], 'css', 0, 0);
  }
  return out;
}
"""

_MISSING_BROWSER_HINTS = ("executable doesn't exist", "browserType.launch", "install chromium",
                          "Looks like Playwright was just installed")


def _installed(path: str | None) -> bool:
    return bool(path) and os.path.isfile(path)


def edge_installed() -> bool:
    """Best-effort detection of Microsoft Edge (used by Playwright channel)."""
    if shutil.which("msedge"):
        return True
    roots = (
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("PROGRAMFILES"),
        os.environ.get("LOCALAPPDATA"),
    )
    return any(_installed(root and os.path.join(
        root, "Microsoft", "Edge", "Application", "msedge.exe")) for root in roots)


def chrome_installed() -> bool:
    """Best-effort detection of Google Chrome."""
    if shutil.which("chrome") or shutil.which("google-chrome"):
        return True
    if sys.platform == "darwin" and _installed(
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        return True
    roots = (
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("LOCALAPPDATA"),
    )
    suffixes = (
        r"Google\Chrome\Application\chrome.exe",
        r"Google\Chrome Beta\Application\chrome.exe",
    )
    return any(_installed(root and os.path.join(root, suffix))
               for root in roots for suffix in suffixes)


def resolve_channel(value: str | None) -> str | None:
    """Map a config value to a Playwright channel (None = bundled Chromium)."""
    value = (value or "auto").strip().lower()
    if value in ("chromium", "bundled", "none", ""):
        return None
    if value in ("msedge", "edge"):
        return "msedge"
    if value in ("chrome", "google-chrome"):
        return "chrome"
    if value == "auto":
        if sys.platform == "win32" and edge_installed():
            return "msedge"
        if chrome_installed():
            return "chrome"
        return None
    log.warning("Unknown browser channel %r; falling back to bundled Chromium", value)
    return None


def _candidate_channels(cfg: Config) -> list[str | None]:
    bcfg = cfg.browser
    requested = str(bcfg.get("channel", "auto") or "auto")
    primary = resolve_channel(requested)
    candidates: list[str | None] = []
    if primary:
        candidates.append(primary)
    if requested not in ("chromium", "bundled"):
        candidates.append(None)
    # preserve order, drop duplicates
    return list(dict.fromkeys(candidates))


def _launch_browser(pw: Any, cfg: Config) -> Any:
    """Launch a system Edge/Chrome channel when possible, then bundled Chromium."""
    proxy = cfg.get("proxy")
    launch_args = {"headless": True, "proxy": {"server": proxy} if proxy else None}
    with _LAUNCH_LOCK:
        if _LAUNCH_STATE["error"]:
            raise BrowserUnavailable(_LAUNCH_STATE["error"])
        candidates = _candidate_channels(cfg)
        preferred = _LAUNCH_STATE["channel"] if _LAUNCH_STATE["resolved"] else _UNSET
        if preferred is not _UNSET and preferred in candidates:
            candidates = [preferred] + [c for c in candidates if c != preferred]
        errors: list[str] = []
        for channel in candidates:
            try:
                browser = pw.chromium.launch(channel=channel, **launch_args)
                _LAUNCH_STATE.update(resolved=True, channel=channel, error=None)
                return browser
            except Exception as exc:  # noqa: BLE001 — Playwright launch errors vary
                label = channel or "bundled Chromium"
                errors.append(f"{label}: {str(exc).splitlines()[0][:140]}")
        message = (
            "No browser available. Install Microsoft Edge or Google Chrome, "
            "or run `playwright install chromium`. Tried: " + "; ".join(errors)
        )
        _LAUNCH_STATE.update(resolved=True, channel=None, error=message)
        raise BrowserUnavailable(message)


def _engine_available(cfg: Config) -> tuple[bool, str | None]:
    bcfg = cfg.browser
    enabled = bcfg.get("enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("false", "0", "no", "off", "")
    if not enabled:
        return False, "browser disabled"
    engine = str(bcfg.get("engine", "auto") or "auto").strip().lower()
    if engine in ("none", "off", "disabled"):
        return False, "browser engine disabled"
    if engine not in ("auto", "playwright", "moli", "camoufox", "scrapling"):
        return False, (f"browser engine '{engine}' is not available; "
                       "use auto, playwright, moli, camoufox or scrapling")
    return True, None



def _absolutize(page_url: str, raw: str) -> str | None:
    raw = (raw or "").strip()
    if not raw or raw.startswith(("data:", "blob:", "javascript:", "#")):
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    from urllib.parse import urljoin
    url = urljoin(page_url, raw)
    return url if url.startswith(("http://", "https://")) else None


def _dedupe_candidates(candidates: list[ImageCandidate]) -> list[ImageCandidate]:
    best: dict[str, ImageCandidate] = {}
    for c in candidates:
        cur = best.get(c.url)
        if cur is None or (c.score, c.declared_width or 0) > (cur.score, cur.declared_width or 0):
            best[c.url] = c
    return list(best.values())


def _new_context(browser, cfg: Config):
    context = browser.new_context(
        user_agent=cfg.user_agent,
        viewport={"width": 1920, "height": 1080},
        accept_downloads=False,
    )
    _block_nonessential(context)
    return context


def _harvest_page(page, url: str, cfg: Config,
                  candidates: list[ImageCandidate], sniffed: set[str]) -> None:
    """Response-sniff + lazy-scroll + DOM harvest for a Playwright-like page."""
    bcfg = cfg.browser

    def on_response(resp):
        try:
            ct = (resp.headers or {}).get("content-type", "").lower()
            if ct.startswith("image/") and resp.status == 200:
                u = resp.url
                if u and u not in sniffed:
                    sniffed.add(u)
                    candidates.append(ImageCandidate(
                        url=u, source="response", score=38, page_url=url))
        except Exception:  # noqa: BLE001
            pass

    page.on("response", on_response)

    # connection resets on filtered/Cloudflare sites are intermittent — a
    # fresh attempt often gets through
    attempts = 3
    for i in range(1, attempts + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=bcfg.get("timeout", 45000))
            break
        except Exception as ge:  # noqa: BLE001
            if i == attempts or "net::ERR_" not in str(ge):
                raise RuntimeError(
                    f"page unreachable after {i} connection attempt(s): {str(ge).splitlines()[0]}"
                ) from ge
            log.debug("goto attempt %d/%d failed (%s) — retrying",
                      i, attempts, str(ge).splitlines()[0])
            page.wait_for_timeout(2500)

    # if an anti-bot challenge is showing, a real browser usually solves it
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        title = (page.title() or "").lower()
        if not any(m in title for m in (
                "just a moment", "attention required", "checking your browser",
                "verifying you are human", "please wait")):
            break
        log.debug("challenge page detected, waiting for auto-solve")
        page.wait_for_timeout(1000)

    # scroll to trigger lazy loading
    steps = bcfg.get("scroll_steps", 12)
    wait = bcfg.get("scroll_wait", 350)
    for _ in range(steps):
        page.evaluate(
            "() => window.scrollBy(0, Math.ceil(document.body.scrollHeight"
            f" / {steps}))"
        )
        page.wait_for_timeout(wait)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(500)

    dom: list[dict[str, Any]] = page.evaluate(_DOM_HARVEST_JS) or []
    for item in dom:
        src = item.get("src") or ""
        kind = item.get("kind") or "dom"
        if kind == "srcset":
            for part in src.split(","):
                bits = part.strip().split()
                if not bits:
                    continue
                u = _absolutize(url, bits[0])
                w = int(bits[1][:-1]) if len(bits) > 1 and bits[1].endswith("w") else 0
                if u:
                    candidates.append(ImageCandidate(
                        url=u, source="dom-srcset", score=30,
                        declared_width=w or None, page_url=url))
        else:
            u = _absolutize(url, src)
            if u:
                score = {"anchor": 50, "data": 35, "img": 22, "css": 12}.get(kind, 20)
                candidates.append(ImageCandidate(
                    url=u, source=f"dom-{kind}", score=score,
                    declared_width=(item.get("w") or None),
                    declared_height=(item.get("h") or None),
                    page_url=url))


def _render_playwright(url: str, cfg: Config, engine: str) -> tuple[list[ImageCandidate], str | None]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], ("playwright not installed (pip install playwright); "
                    "system Edge/Chrome is used automatically when available")

    candidates: list[ImageCandidate] = []
    sniffed: set[str] = set()
    error: str | None = None
    try:
        with sync_playwright() as pw:
            if engine == "moli":
                target = str(cfg.browser.get("moli_url") or "http://127.0.0.1:9222")
                try:
                    browser = pw.chromium.connect_over_cdp(target)
                except Exception as exc:  # noqa: BLE001
                    raise BrowserUnavailable(
                        f"Moli is not reachable at {target}. "
                        f"Run `moli serve --layout --resource` first. ({exc})"
                    ) from exc
            else:
                browser = _launch_browser(pw, cfg)
            context = None
            try:
                context = _new_context(browser, cfg)
                page = context.new_page()
                _harvest_page(page, url, cfg, candidates, sniffed)
            finally:
                if engine == "moli":
                    # Leave the Moli server running for the next page.
                    if context is not None:
                        try:
                            context.close()
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    browser.close()
    except BrowserUnavailable as e:
        error = str(e)[:400]
        log.debug("render unavailable for %s: %s", url, error)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        error = msg[:300]
        if any(h in msg.lower() for h in _MISSING_BROWSER_HINTS):
            error = ("Chromium not installed for Playwright. "
                     "Run: playwright install chromium")
        log.debug("render failed for %s: %s", url, msg)
    return _dedupe_candidates(candidates), error


def _render_camoufox(url: str, cfg: Config) -> tuple[list[ImageCandidate], str | None]:
    try:
        from camoufox.sync_api import Camoufox
    except ImportError:
        return [], ("camoufox not installed (pip install camoufox && camoufox fetch)")

    candidates: list[ImageCandidate] = []
    sniffed: set[str] = set()
    error: str | None = None
    proxy = cfg.get("proxy")
    try:
        with Camoufox(
            headless=True,
            proxy={"server": proxy} if proxy else None,
            geoip=bool(cfg.browser.get("camoufox_geoip", False)),
        ) as browser:
            context = _new_context(browser, cfg)
            page = context.new_page()
            _harvest_page(page, url, cfg, candidates, sniffed)
    except Exception as e:  # noqa: BLE001
        error = str(e)[:300]
        log.debug("camoufox render failed for %s: %s", url, error)
    return _dedupe_candidates(candidates), error


def _render_scrapling(url: str, cfg: Config) -> tuple[list[ImageCandidate], str | None]:
    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        return [], ("scrapling not installed (pip install 'scrapling[fetchers]' "
                    "&& scrapling install)")
    try:
        page = StealthyFetcher.fetch(
            url,
            headless=True,
            solve_cloudflare=bool(cfg.browser.get("scrapling_solve_cloudflare", True)),
        )
        html = getattr(page, "html_content", None)
        if callable(html):
            html = html()
        if not html:
            html = getattr(page, "body", None) or getattr(page, "html", None)
        if isinstance(html, bytes):
            html = html.decode("utf-8", "replace")
        if not html:
            return [], "scrapling returned no HTML"
        from .extract import extract_candidates
        from .rules import is_junk
        candidates = [
            c for c in extract_candidates(url, html)
            if not is_junk(c.url, cfg.include_svg)
        ]
        return _dedupe_candidates(candidates), None
    except Exception as e:  # noqa: BLE001
        return [], f"scrapling failed: {str(e)[:260]}"


def render_page(url: str, cfg: Config) -> tuple[list[ImageCandidate], str | None]:
    """Load *url* in a headless browser using the configured engine.

    ``auto``/``playwright`` use system Edge/Chrome then bundled Chromium.
    ``moli`` connects to a running Moli CDP endpoint. ``camoufox`` and
    ``scrapling`` are opt-in stealth engines. Returns
    (candidates, error_message) — error_message is None on success.
    """
    available, reason = _engine_available(cfg)
    if not available:
        return [], reason
    engine = str(cfg.browser.get("engine", "auto") or "auto").strip().lower()
    if engine == "scrapling":
        return _render_scrapling(url, cfg)
    if engine == "camoufox":
        return _render_camoufox(url, cfg)
    return _render_playwright(url, cfg, engine)


def _block_nonessential(context) -> None:
    """Abort font/css/media requests so rendering is faster; keep images+XHR."""
    from playwright.sync_api import Route

    blocked_types = {"font", "stylesheet", "media"}
    extra = ("google-analytics.com", "googletagmanager.com", "doubleclick.net",
             "facebook.com/tr", "scorecardresearch.com", "hotjar.com")

    def handler(route: Route):
        if route.request.resource_type in blocked_types:
            route.abort()
            return
        url = route.request.url.lower()
        if any(h in url for h in extra):
            route.abort()
            return
        route.continue_()

    try:
        context.route("**/*", handler)
    except Exception as e:  # noqa: BLE001
        log.debug("route blocking setup failed: %s", e)
