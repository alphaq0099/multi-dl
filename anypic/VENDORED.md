# Vendored anypic-dl

This directory is a vendored copy of **anypic-dl**, the universal image-page
engine. The upstream release is **1.1.0**; the vendored package reports
**1.2.0** because MULTI_DOWNLOADER carries integration patches:

- `layout: flat|domain` so the dispatcher owns the host folder.
- `cancel_event`, `transfer_hook`, `batch_hook`, and `progress_hook` hooks used
  by the backend adapter for Textual progress and stop handling.
- Browser engine selection (`browser.engine`, `browser.channel`) with system
  Edge/Chrome channels and bundled Chromium fallback; optional Moli CDP,
  Camoufox and Scrapling adapters.
- Config isolation (`load_config(read_config=False)`) and portable gallery-dl
  paths.
- WAL + busy timeout for the state DB and stale-file verification.
- Ranged GET probing uses the response headers instead of a second HEAD request;
  `quiet` skips Rich progress and gates pipeline prints in embedded mode; HTML
  parsing is capped by `max_html_bytes`; failed downloads remove their `.part`
  file.
- Child `download_files` rows are Additive: the app archive owns that table and
  the adapter only supplies `downloaded_files` / `downloaded_file_urls`.

Keep these patches in sync when updating the upstream copy. The upstream
license is MIT; see `LICENSE` in this directory.
