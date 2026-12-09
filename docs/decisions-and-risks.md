# Decisions & Risks Log

Running log required by the architectural-hardening workflow. Keep entries short; link
to the audit/PR for evidence. Three buckets: confirmed bugs fixed, behavior-preserving
cleanups, ambiguous behavior changes / deferred items (need sign-off).

Audit: [`docs/architecture-audit-2026-12-05.md`](architecture-audit-2026-12-05.md)

---

## 1. Confirmed bugs fixed

### Wave 1 (2026-12-05)
- **P1a — dispatcher state I/O blocked the event loop.** `core/dispatcher.py` now routes
  `archive.get_by_url`, `mark_status`, `add_batch`, `add`, `count_remaining`, `list_all`,
  `get_pending_items`, `get_next_eligible`, `save_failed_urls` through
  `await run_blocking(...)`; `_sync_pending_display` is async and awaited everywhere.
  Regression: `tests/test_audit_regressions.py::test_dispatcher_state_io_runs_off_event_loop`.
- **P1b — cancel during the claim write orphaned an item in DOWNLOADING.** Claim
  ownership is tracked (`pending_claim`) and handed to the worker task before any
  further await; `QueueManager.release_claim` requeues only if this process still owns
  the item. Both `run()` and `run_live_watcher()`. Regression:
  `test_cancel_during_claim_requeues_item`.
- **P2 — clipboard watcher could run twice.** New
  `core/clipboard.ClipboardWatcherController` owns exactly one loop; `start()` awaits an
  in-flight `stop()`; GUI uses it and awaits shutdown on close. Regressions:
  `tests/test_clipboard.py` (4 controller tests).
- **P3 — GUI settings save was a partial commit.** `ConfigManager.update_many`
  validates one candidate, saves once, and rolls memory back if `save()` fails; the GUI
  uses it and re-checks `is_downloading` after the await. Regressions:
  `test_update_many_is_atomic`, `test_update_many_rolls_back_when_save_fails`.
- **P12 (targeted) — silent file-move failures.** Cyberdrop flatten/de-duplicate now
  log `OSError` instead of discarding it, so a wrong display path is diagnosable.
- **Teardown hardening (review follow-up).** `run()`/`run_live_watcher()` cancel and join
  workers before a best-effort claim release, and a release failure is logged instead of
  skipping teardown.
- **Secrets rollback (review follow-up).** `update_many` snapshots and restores both
  `config.json` and `config.secrets.json` if a save fails after the private write.
- **Shutdown latch (review follow-up).** `ClipboardWatcherController.shutdown()` prevents
  a `start()` suspended on an in-flight stop from resurrecting the watcher after close.

Verification: full suite **254 passed, 2 skipped in 41.16s**; independent read-only
review of the wave (one major + two minor findings) fixed before completing the wave,
plus three narrow follow-ups from the verification pass.

### Wave 2 (2026-12-05)
- **P4 — single status owner.** `core/status.py` declares the explicit transition
  table; `QueueManager.mark_status`, `retry_failed`, and `release_claim` use it.
  Unknown/retired persisted statuses (including `paused`) load as a retryable `FAILED`
  with an explanatory message and the queue file is repaired, instead of aborting
  startup. `TaskStatus.PAUSED` removed. Regression: `tests/test_status.py`.
- **P5 — one failover selector (live path).** `core/failover.py::choose_failover` owns
  chain order, enable flags, and `can_handle` willingness; the dispatcher's inline copy
  is gone. Backend-level direct-API failover branches remain (explicitly supported,
  dead under the dispatcher) pending Wave 3 deletion. Regression: `tests/test_failover.py`.
- **P7 (partial) — anypic cancellation.** A shared `threading.Event` flows from the
  backend through `Fetcher` (get/head/download and the probe phase) into `Downloader`,
  which aborts between chunks, skips remaining probes/downloads, and removes its
  partial file. Stop no longer waits out a full album or probe phase. In-flight engine
  retries and an already-running Playwright render remain bounded by their own
  timeouts. The unbounded worker-join itself is unchanged on purpose: abandoning a
  thread while it holds engine state would violate the join-before-release invariant;
  a bounded join needs an ownership redesign. Regression:
  `tests/test_anypic_downloader.py`.
- **P8 — settings + loader registry.** `core/settings.py` is the single source for engine
  limits/aliases and credential env maps; dead `cyberdrop_dl` schema keys removed;
  `core/backend_config.py` replaces four drifted sandbox loaders and logs malformed
  files. Regressions: `tests/test_backend_config.py`, settings/env tests.
- **P11 — archive SQLite.** WAL + 15 s busy timeout before the WAL switch, with a
  once-per-manager fallback warning when WAL is unavailable; regression in
  `tests/test_archive.py`.
- **AnyPic hardening (app v4.9.0 / vendored engine 1.2.0).** The vendored package no
  longer reads or writes the host `config.json`: `load_config(read_config=False)` merges
  defaults + `configs/anypic-dl.json` + task overrides only. The hardcoded gallery-dl
  executable/config paths are gone (`shutil.which` + `None`), and the gallery-dl bridge
  is portable again. The browser tier now resolves `browser.engine` and
  `browser.channel`: on Windows it launches the installed Edge via Playwright
  (`channel="msedge"`), then Chrome, then bundled Chromium only as a fallback; launch
  failures are cached for the process with an explicit “install Edge/Chrome or run
  playwright install chromium” message. AnyPic’s state DB uses WAL + 15 s busy timeout,
  drops a cached image row when its file disappeared (`verify_file_exists`), and
  survives two concurrent engine slots. Multi-file pages get a readable
  `"<slug> (N files)"` archive name plus `container`/`file_count` metadata; one
  container row per page is the chosen model (per-file rows would flood the
  archive). Pages whose images were all already saved are also recorded
  (`record_skipped`, pointing at an existing file for verification), so a later
  add skips immediately instead of reprocessing the page. The vendored tree now records its origin/patches in `anypic/VENDORED.md` and carries
  the upstream MIT notice in `anypic/LICENSE`. Routing: bare homepages go to
  yt-dlp unless `anypic_dl.claim_homepages` is true; `GalleryDlBackend` no longer
  claims gallery-dl's bare `DirectlinkExtractor`, so direct image links reach
  anypic consistently. Tests cover homepage routing, `claim_homepages`,
  Directlink ownership, all-skipped recording, and multi-file entries. Probing
  now reuses the ranged GET's headers instead of a second HEAD request (roughly
  halving probe requests); embedded runs set `quiet` to skip Rich progress,
  HTML parsing is capped by `max_html_bytes`, and failed downloads delete their
  `.part` file. Embedded runs gate pipeline prints on `quiet` instead of
  replacing the global anypic console; no-image failures now include the tier
  and last notes. Optional `browser.engine` values `moli`, `camoufox` and
  `scrapling` are opt-in (default remains Edge/Chromium); `download_files`
  child rows are additive and `archive --files` exposes them. CI now tests
  Windows, Linux and macOS. Telegram bot/VPS work is recorded in `ROADMAP.md`
  for later. Deferred:
  homepage/video routing heuristics beyond site roots, and live validation of the
  optional Moli/Camoufox/Scrapling engines.
- **GUI handler I/O.** Add/remove/retry/clear/start handlers and the busy-branch enqueue
  now use `run_blocking`; remove errors are surfaced. Stats/archive renders still read
  synchronously (deferred).

Verification: full suite **279 passed, 2 skipped in 41.85s**.

### Wave 4 (2026-12-05)
- **Cyberdrop zero-file policy decided.** A clean exit (code 0, no engine error) with no new
  files is now `SKIPPED` (already-complete/empty album), not a failure or failover. A
  non-zero exit or detected `ERROR`/unsupported line still fails over to gallery-dl (when
  eligible) or raises. Skip detection no longer depends on stdout wording.
- **Fallback consolidated.** The three cyberdrop→gallery blocks (not installed, zero-file
  error, partial failure) share one `_failover_to_gallery` helper with consistent guards,
  task construction, and `_is_failover` marking. Direct-API behavior is retained.
- **Cancellation audit.** TeraBox already honors a cooperative `cancel_event` in both
  resolve and download loops; yt-dlp/gallery/cyberdrop were already covered. No code
  change needed; the unbounded join remains deliberate (join-before-release invariant).
- **Claim ownership regression.** Added a test that `release_claim` refuses a live foreign
  PID and requeues only this process's claim.

Verification: full suite **299 passed, 2 skipped in 57.97s**; ratchet OK (Any 125,
silent excepts 57, status writes 0, ruff 94).

### Wave 5 (2026-12-05)
- **Shutdown watchdog:** `run_blocking` logs "worker still stopping after Ns" while it
  waits out a cancelled thread; it never abandons the worker (join-before-release
  invariant preserved). Tests: `tests/test_workers_watchdog.py`.
- **TLA+ formal model:** `formal/QueueClaim.tla` + Fixed/Buggy configs. TLC verified
  locally (v1.6, Java 8): Fixed passes, `Buggy_NoCAS` fails with
  `SingleActiveDownload`, `Buggy_ReleaseWithoutOwnerCheck` fails with
  `NoDownloadOutsideDownloading`. CI `formal` job runs TLC 1.8.0 (SHA-256 pinned).
  Lean deliberately skipped — the six-state table is exhaustively tested already.
- **GUI/CI polish:** debounced archive search/filter; actions bumped to checkout v7,
  setup-python v7, setup-java v6.

Verification: full suite **301 passed, 2 skipped**; ratchet OK.

### Wave 6 (2026-12-06)
- **GUI Stop:** cancels the active batch and requeues interrupted items; the UI shows
  "Stopping…" and restores buttons when the dispatcher unwinds.
- **URL guard:** only http/https/tg; loopback/private/link-local/reserved literals and
  localhost names are blocked at ingestion. `network.allow_private_hosts` is the explicit
  LAN opt-in. DNS-resolution and redirect residual documented in `core/url_guard.py`.
- **Disk preflight:** `general.min_free_space_mb` (default 500, 0 disables) checked
  off-loop before each task; low disk fails the item with a clear error.
- **CI/ratchet:** per-file E402 exemptions for intentional late imports; ruff baseline
  94 → 41.

Verification: full suite **323 passed, 2 skipped**; ratchet OK.

### Wave 7 (2026-12-06): reddit media-redirect fix
A real-world report: `reddit.com/media?url=<i.redd.it …>` failed with
"gallery-dl returned status code: 4". Root causes and fixes:
- **Unwrap redirect pages** (`core/url_unwrap.py`): `reddit.com/media?url=…` is an
  interstitial, not an extractor URL. Ingestion now stores the embedded media URL
  (queue, CLI, GUI, watcher) and the embedded target still passes the URL guard.
- **gallery-dl exit codes explained**: exit 4 is `ExtractionError` (not "unsupported
  URL", which is 64). Errors now read "gallery-dl failed (exit 4: extraction failed…)".
- **Auth-cookie retry was dead code**: it triggered on exit 20, which gallery-dl never
  returns. It now triggers on 8 (bot challenge) and 16 (authentication/authorization).
- **Failover widened**: gallery-dl's chain is now cyberdrop → **yt-dlp** → anypic
  (`enable_failover_to_ytdlp`, default on), so media pages yt-dlp can extract are
  covered when gallery-dl cannot.
- Verified live: the reported URL now downloads (90.6 KB, `downloads/gallery-dl/reddit/`).

Verification: full suite **329 passed, 2 skipped**; ratchet OK.

### Wave 8 (2026-12-06): Textual TUI (real)
- **`tui/app.py`** implements the tabbed terminal UI and `python multi-dl.py tui`:
  Add Links · Downloads · Queue · Failed · Archived · Settings (logs in a Ctrl+L modal).
- **Add Links** validates/unwraps links with the shared guard and queues them only when
  the user presses **Add to Queue** (or **Enter** in the link box); **Jump Queue** adds at
  priority and starts the quiet background `QueueDispatcher` runner (with
  `GuiMultiBarTracker`). Nothing auto-starts. Links may be space- or line-separated;
  `LinkInput` submits on Enter, inserts a newline on Ctrl+J (Shift+Enter too where the
  terminal reports it — Textual's win32 driver delivers Shift+Enter as plain Enter).
  **Filter** opens link-aware options (audio/video/images, resolution, force/no-archive);
  Stop requeues; Watch toggles the shared clipboard controller. Priority ▲/▼ flash
  dark-on-lavender while pressed and the chosen direction stays accent in the cell.
  Toasts use `general.notification_timeout` (1–60 whole seconds, default 4), editable
  under Settings → Notifications → **Notification duration**; the TUI's `notify`
  override applies it to every toast unless a call passes its own timeout.
- **Runner singleton:** `_ensure_runner` is serialized with an asyncio lock. Concurrent
  calls (auto-run tick + Retry/Add/Load Save) could previously start two dispatchers
  sharing one Telethon client/session and archive DB, producing `database is locked`,
  a `NoneType.is_user_authorized` close race and truncated Telegram streams. One runner
  now owns the batch; retries reuse it.
- **Default interface:** `general.default_interface` (`cli` or `tui`, default `cli`)
  decides what a bare `multi-dl` / `python multi-dl.py` launches. Set it with
  `multi-dl default tui` or `multi-dl default cli`; `multi-dl default` shows the
  current value. The setting is schema-validated (only `cli`/`tui`) and also editable
  via `config set default_interface tui`.
- **Live queue additions:** the dispatcher used `asyncio.wait(..., timeout=None)` while
  tasks were active, so links added mid-batch (Yandex Disk next to a running Mega
  folder, an X gallery) sat queued until that download finished. The wait now times
  out every 0.3 s and re-checks the queue, so new items start immediately within the
  engine/domain limits even when another download is still running.
- **Google Drive** (`drive.google.com`, `docs.google.com`,
  `drive.usercontent.google.com`) and **Yandex Disk** (`disk.yandex.com`,
  `disk.yandex.ru`, `yadi.sk`, `disk.360.yandex.*`) route to `cyberdrop-dl`, whose
  crawler supports them; yt-dlp remains the last-resort failover. Previously the Drive
  hosts were missing from the adapter/router, so Drive fell through to yt-dlp and
  surfaced its internal TypeError instead of a clean scrape error.
- **View-only Yandex links:** a public Yandex folder whose owner disabled downloads
  makes cyberdrop-dl's per-file scrape return 500 and used to fall through to yt-dlp
  (“No video formats found”). After a zero-file Yandex outcome the backend asks the
  public API for a download href; an empty href means the link is view-only, so it
  raises `ViewOnlyLinkError` with an explicit message and the dispatcher skips
  failover. Browser previews still work for these links, but no engine can save the
  originals.
- **Queue** is a real table (`# Engine Link Host Destination Priority`) whose column
  widths adapt to the pane on every refresh (one cell reserved for a vertical
  scrollbar), so the table always fills the width and never shows a horizontal
  scrollbar; clicks on the left/right half of a Priority cell move the
  item to the top/bottom (`QueueManager.set_priority`, max+1 / min-1). There is no
  selected-item detail line and no Clear-finished button — completed items move to
  Downloads/Archived automatically. New links auto-start: **Download**/Enter enqueue and
  run, **Pause** stops claiming new items while active cards finish, and **Resume**
  continues (a queue persisted from a previous session does not auto-start). **Save For
  Later** appends validated links to `data/saves/<name>.txt` (append+dedupe, never
  queues); **Load Save** (far left in Queue) reads one, skips URLs already active, and
  enqueues+starts the rest. Cards are click-selectable; `x`/`Del` stops only that worker
  (`QueueDispatcher.cancel_item`) and moves the item to Failed (`Retry` resumes),
  while `s` stops the batch and re-queues interrupted items.
  Actions are Load Save, Remove, Retry failed, Resume/Pause, flush under the table.
  **Downloads** shows 3-row active cards (title,
  metrics, status — no extra top padding); the engine label and left bar are
  colour-coded per engine using the CLI palette (yt-dlp red, gallery-dl yellow,
  telegram blue, terabox cyan, cyberdrop magenta, anypic green); the progress bar
  uses the same engine colour via per-engine CSS classes. Row 1 is engine + short
  site (backend extractor or `URLRouter.get_host_identifier`) + the gallery title
  (falling back to the file name), ellipsized so it never crowds the row. Row 3 is
  the current file name + file counter on the left and the one-line phase/status on
  the right (ellipsized). Cards get a 7% engine-coloured background tint; the
  percentage and file counter use the engine colour, resolving/waiting phases are
  amber, errors red, and the header colours FFmpeg/PO state. **Failed** retries;
  **Archived** searches
  SQLite; **Archived** puts the search box and Refresh on one top row (freeing the
  rest of the pane for the table), fits File/Engine/Site/Size/Downloaded to the
  pane with no horizontal scrollbar, right-aligns Size and the date, truncates
  long names with an ellipsis, shows an empty-state line, and reloads when the
  tab opens and refits on the next 0.5s tick if the table was measured at width 0;
  it loads the 50 newest entries and appends the next 50 when the table is scrolled
  near the bottom (search results page the same way; Refresh resets to 50),
  (two cells reserved for the vertical scrollbar, so no horizontal bar appears).
  The **Failed** table also fits the pane (two scrollbar cells reserved),
  truncating long engine errors with an ellipsis instead of overflowing sideways;
  The Failed actions are Clear failed · Details · Retry all · Retry selected;
  Details opens a modal with link/engine/host/added time, a normalized **Reason**
  and the full raw output below it. `core/error_text.error_reason` strips engine
  wrappers (including `yt-dlp download failed...fallback...cookies:`), takes the
  last line of multi-line output and removes `ERROR:` markers, so the table shows
  the root cause instead of the wrapper. Clearing/removing the last item forces the
  Failed/Queue refresh with a `None` signature so empty results also clear the
  rows. **Settings** exposes an Engines group: **Engine settings** lists each engine's
  concurrency and native config file, and opens a per-engine modal with the
  concurrency input, a masked read-only config preview, **Open in editor** (default
  OS app), optional **Create from example**, and Save (writes `engine_limits`).
  Engine-native options stay in `configs/*` and `config edit`/`config set` in the
  CLI. The Settings **Open auth wizard (CLI)** button opens a separate terminal
  window running `python multi-dl.py auth` (Windows `CREATE_NEW_CONSOLE`; a
  terminal emulator elsewhere). The TUI keeps running and reloads config when the
  child exits; if no window can be spawned it falls back to suspending the TUI, and
  otherwise shows the command.
  **Settings** has a scrollable form with a sticky 3-row footer (dirty marker,
  Revert, Save, Auth). Save/Revert are disabled until something changes; numeric
  fields are validated before the atomic save. **Logs** is a `Ctrl+L` modal fed by a
  bounded handler. Toast notifications dock top-right and only the newest is kept
  (the rack is cleared before adding the new toast, so it replaces in place); the
  Watch toggle is a one-row `○ watch`/`● watch` control with hover/press colours;
  button tooltips are disabled; the Add Links action row is docked at the pane bottom
  and empty hint rows are hidden so buttons never cross the box. A finished batch
  toasts its counts; when every item was deduped the toast says **Already downloaded**
  and points at Advanced → **Force re-download**, because skipped items never appear
  as download cards.
- **Colour pass:** header/tab bar get a 3–4% purple wash, table headers are lavender,
  Queue/Failed/Archived engine cells use the engine palette, and the status bar colours
  Running green / Paused-Stopping amber / failed red; the purple accent remains for
  navigation and actions.
- **Download cards:** the inner `Bar` stretches to the whole metrics row (`width: 1fr`),
  so the track has no blank tail; the footer reads count → file name, left aligned and
  ellipsized, with the phase/status docked at the right.
- **Design language** matches the agreed reference: dark low-contrast surfaces, one
  purple accent, floating labels, borderless tables, left-accent download cards, a
  zero-gap rounded chrome, and a bold gradient "Multi-Downloader" wordmark
  (terminal fonts cannot be scaled; weight/gradient is the limit). Quit is a clickable button at the right end of the tab
  bar (Ctrl+Q still works); logs are Ctrl+L. Buttons are borderless flat blocks so the widget box *is*
  the visible boundary in every state (Textual's `solid` border draws its line a
  half-cell inside the fill, which made idle look smaller and hover look spilled).
  `reverse` and the 5% focus `background-tint` are neutralised: hover raises the
  surface, focus fills the block with the accent and switches to dark text. Tabs use
  the same logic as full-height blocks (3 rows, 1-cell gaps) and the bar itself has
  no border, so it still costs only 3 rows and labels centre on the middle row:
  hover raises the surface, the selected tab keeps a `#2a2340` fill, and the
  animated underline is hidden. The Add Links input flexes (`1fr`, min 5) so the action row sits at the
  bottom of the content pane. `support/tui_screenshot.py` regenerates previews from
  seeded state.
- **Desktop GUI is now maintenance-only** (feature work stops; it still works).
- Known limitations (recorded): engine concurrency changes apply on the next batch; TUI
  refresh polls at 0.5 s. Backend stdout/stderr and Python warnings are redirected into
  the in-app Logs modal (Ctrl+L) while the TUI runs, so they no longer paint over the
  alternate screen; the streams are restored on exit.
- Headless TUI tests cover boot/tabs, guard+queue, retry, real dispatcher batches,
  Archived paging, Failed details/reasons, Engine settings, paste and stdout capture.

Verification: full suite **333 passed, 2 skipped**; ratchet OK.

## 2. Pure structural / DRY cleanups (behavior-preserving)

### Wave 1 (2026-12-05)
- Single `update_many` write path for config (GUI went from ~14 full read/write cycles
  to one).
- Single-owner watcher lifecycle replaces ad-hoc task/event flags.
- `QueueManager.release_claim` centralizes claim rollback.

### Wave 3 (2026-12-05)
- `core/formatting.py`: one `format_bytes` used by the TUI and GUI.
- `core/batch_render.py`: TeraBox and Telegram now share one dual-line renderer
  (previously ~150 duplicated lines each); `_visible_len` delegates to `str_width`.
- `core/media.py`: one extension→`MediaType` map for cyberdrop and terabox (union).
- `ConfigManager.set_runtime` + `silence_run_notifications` replace four copy-pasted
  `config._data` mutations.
- GUI queue/archive render reads now go through `run_blocking`.
- Dead `PHASE_LABELS` removed; the unreachable-but-wrong `update` argparse branch now
  maps engines correctly.
- CI (Windows pytest) + `support/ratchets.py` (Any count, silent-except count, direct
  status writes, ruff violations) + Hypothesis property tests.
- Python 3.10 compatibility restored for the four PEP 701 f-strings; the CI pin is
  verified with `ruff --target-version py310 --select E9`.
- Windows persistence hardening: `atomic_text_write` now retries `os.replace` for
  transient `WinError 5/32` (a reader or scanner holding the target open), and
  `QueueManager.save` snapshots the queue *inside* the file lock so overlapping
  saves cannot write a stale view. Regression: `tests/test_storage.py`; the
  concurrent-slot test passed 8/8 repeated runs.

Verification: full suite **296 passed, 2 skipped in 50.19s**; ratchet baseline
tightened to Any 125 / silent excepts 57 / direct status writes 0 / ruff 94 (from 108).

Remaining after Wave 4:
- Bounded worker join (needs per-run ownership redesign; all engines now cancel
  cooperatively, so this is a shutdown-watchdog concern, not a stop-path one).
- Remaining GUI polish; optional TLA+/Lean artifacts (see audit §8).

## 3. Ambiguous behavior changes / deferred (need sign-off)

| Item | Question | Decision | Status |
|------|----------|----------|--------|
| Unknown persisted queue status | Boot with item `FAILED` (recoverable) vs fail-loud `ConfigError` | Tolerant load + visible error | done (Wave 2) |
| `TaskStatus.PAUSED` | Implement pause/resume vs remove enum value | Removed (never assigned) | done (Wave 2) |
| Cyberdrop zero-files policy | Failover/raise on any zero-file run vs treat as `SKIPPED` unless non-zero exit | Clean exit + no files → `SKIPPED`; engine error → failover/failure | done (Wave 4) |
| Backend-level failover | Delete (dispatcher is the only live path) vs keep as explicit direct-API feature | Keep behavior, but consolidate three cyberdrop blocks into one helper; dispatcher remains the live owner | done (Wave 4) |
| CI workflow + formal toolchain | Add `.github/workflows` (pytest/ruff, later TLA+/Lean) | Windows CI added; formal artifacts still optional | done (green on Python 3.10, run 47548865175) |
| GUI interactive prompts | Disable credential `input()` in GUI/worker contexts | Disabled + actionable setup error | done (Wave 3) |
| Desktop GUI direction | Keep investing vs freeze | Maintenance-only; TUI is the flagship terminal experience | done (frozen 2026-12-06) |
| TUI design language | Plain vs styled terminal UI | Dark, low-contrast, purple accent, floating labels, borderless tables, key bar | done (Wave 8) |
| `domain_limits.max_per_domain` | Schema default 1 vs local `config.json` 3; same-host cyberdrop tasks serialize on the destination lock while holding scheduler slots | Document lock behavior; consider counting lock wait as blocked | open |

### Deferred from Wave 1 review
| Item | Why deferred | Proposal |
|------|--------------|----------|
| GUI stats/archive renders still do sync queue/SQLite reads | Lower-frequency UI paths | done in Wave 3 (async + generation guard) |
| Thread-pool sharing between downloads and state I/O | Default executor is shared; no starvation observed at current limits | Wave 5: dedicated 1-2 thread executor if profiling shows contention |
| Backend-level failover branches | Kept as explicit direct-API behavior | done in Wave 4 (consolidated into one helper) |
| Bounded worker join in `run_blocking` | Force-abandon would break the join-before-release lock invariant | Wave 5: shutdown watchdog + per-backend cancellation audit (all engines now cooperative) |
| GUI settings while a watcher-triggered download starts | Fixed with a post-await `is_downloading` re-check + "restart to apply" toast | done in Wave 1; keep test coverage if handler logic grows |

## 4. Refuted during audit (do not re-flag)

- Cyberdrop concurrent same-directory attribution race — prevented by
  `@exclusive_destination` OS lock (`backends/cyberdrop_backend.py:38-49,420`).
- Pending-archive infinite retry — `retry_pending` uses `upsert=True`.
- `update <engine>` user-facing target bug — fast-path is correct; argparse branch is
  unreachable.
- Uncaught `ValueError` on invalid queue status — converted to `ConfigError`.
- Stale dispatcher closure in clipboard watcher — free variable rebinding works.
- Concurrent GUI downloads — `is_downloading` is set before the first await.
- Dispatcher counter stomping — latent only; no live overlap.
- GUI tracker memory leak — slots/history are bounded.
