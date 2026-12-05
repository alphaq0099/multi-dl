# Architecture & Hardening Audit — MULTI_DOWNLOADER

**Date:** 2026-12-05
**Branch:** `Review` (created from `f0b0215`)
**Scope:** first-party Python (~13,495 LOC, 42 files) + tests + config layering
**Mode:** read-only audit. No application code was changed. User's uncommitted work in
`backends/cyberdrop_backend.py` and `tests/test_cyberdrop.py` was left untouched.
**Baseline:** `244 passed, 2 skipped in 62.36s` before remediation (see Verification
appendix). Wave 1 outcome is recorded in §8.1: `254 passed, 2 skipped in 41.16s`.

---

## 1. Executive summary

The codebase is in better shape than its size suggests: it already has process-safe
state files, an OS-level destination lock, a queue claim/CAS, out-of-process
gallery-dl isolation, secret/file-path hardening, and a meaningful regression suite.
The problems are concentrated in **state ownership, async hygiene, and duplicated
backend plumbing**, not in missing fundamentals.

Top risks, in order:

| # | Risk | Severity | Confidence |
|---|------|----------|------------|
| P1 | Synchronous queue/archive I/O (file locks, full JSON rewrites, SQLite) runs directly on the asyncio event loop; cross-process contention freezes **all** downloads and the GUI | High | Confirmed |
| P2 | Clipboard auto-watcher has no task handle; an off→on toggle within one poll interval starts a second loop → duplicate downloads/queue entries | High | Confirmed |
| P3 | GUI settings save persists 13 keys one-by-one (14 full read/write cycles) and can leave a **half-applied config** if a later value is invalid | Medium-High | Confirmed |
| P4 | Queue status has no transition table; `PAUSED` is dead; one unknown status string aborts startup (fail-loud but unrecoverable in-app) | Medium | Confirmed |
| P5 | Backend-level failover is dead on every live path (dispatcher always sets `_managed_failover`), yet 5 branches and their tests are maintained; magic option flags cross layers | Medium | Confirmed |
| P6 | Console-attached GUI (`multi-dl-gui.bat/.ps1`) reports "interactive", so first-run Telegram/TeraBox credential prompts can block the UI event loop / hang a hidden worker | Medium | Confirmed |
| P7 | Cancellation joins blocking workers with no timeout; anypic never receives a cancel signal → "Stop" can wait for a full album download | Medium | Confirmed |
| P8 | Config drift: dead `cyberdrop_dl` schema keys, 3 divergent env-credential maps, duplicated engine limits | Medium | Confirmed |
| P9 | No project CI, no lint/typecheck config, and tests that exercise dead failover paths instead of the live dispatcher path | Medium | Confirmed |
| P10 | ~290 LOC of triplicated batch renderers, 4 divergent config loaders, duplicated media/format maps | Low-Medium | Confirmed |

**No correctness bug was found in the user's uncommitted cyberdrop change.** The new
CLI flags are valid for the installed engine (10.17.3), but the new zero-files
behaviour has untested edge cases and needs an explicit product decision (§6).

### Corrections from adversarial review (do not re-flag these)

A candidate "cyberdrop concurrent same-folder attribution race" was **refuted**:
`@exclusive_destination` (`cyberdrop_backend.py:38-49`, applied at `:420`) holds an
OS lock on `output_dir` for the whole download, and the after-scan happens inside it.
Likewise refuted: duplicate pending-archive retry (uses `upsert=True`), the `update`
subcommand's user-facing target handling (fast-path is correct; the broken branch is
unreachable), "uncaught ValueError on bad status" (it is re-raised as `ConfigError`),
stale-closure dispatcher use in the watcher (rebinding is visible), and memory leaks in
the GUI tracker. Details in §7.

---

## 2. Method

1. **Architecture map** — full read of `core/`, `backends/`, `anypic/`, entry points,
   configs, tests, plus README claims.
2. **Evidence pass** — every candidate finding was re-read at the cited lines, and
   callers/reachability were checked against the live CLI and GUI paths.
3. **Independent adversarial review** — a fresh read-only session attempted to refute
   20 candidate findings. Verdicts: 5 confirmed, 15 partial/refuted; 3 new issues
   surfaced (event-loop I/O, partial config commit, GUI prompt deadlock).
4. **Baseline verification** — full pytest run; engine flag verification against the
   installed `cyberdrop-dl` binary; git tracking check for secrets.

---

## 3. Architecture map (condensed)

| Layer | Files | Role |
|-------|-------|------|
| Entry points | `multi-dl.py` (1846), `multi-dl-gui.py` (1437) | CLI/interactive shell; Flet GUI; both drive the same dispatcher |
| Orchestration | `core/dispatcher.py` (648) | Per-item tasks, engine/domain semaphores, archive dedup, generic failover |
| Queue/state | `core/queue_manager.py` (351), `core/storage.py` (142), `core/models.py` (116) | JSON queue + OS file lock + CAS claim; atomic writes; dataclasses/enums |
| Archive | `core/archive.py` (311) | SQLite dedup/history, deferred writes |
| Routing | `core/router.py` (534) | Domain map → `can_handle` → anypic fallback |
| Backends | `backends/*.py` (5,500+) | 6 engines behind a 47-line `BaseBackend`; no shared implementation |
| TUI/GUI progress | `core/terminal.py` (885), `core/gui_tracker.py` (254) | Thread-safe slot canvas; GUI mirror |
| Config | `core/config.py` (701), `configs/*.json` | Deep-merge schema, public/secret split, per-engine sandboxes |
| Vendored | `anypic/` (1,464), `tools/pot-provider/` | Generic image engine; Node PO-token sidecar |
| Tests | `tests/` 26 files (~4,300) | Strong regression suite incl. `test_audit_regressions.py` (36 tests) |

**Live paths:** CLI direct/batch/queue → dispatcher; GUI → dispatcher with
`GuiMultiBarTracker`; `watch` → `run_live_watcher`. gallery-dl always runs out of
process (`core.gallery_process` / `core.gallery_worker`).

### What is already healthy (keep it)

- Atomic JSON writes (`tempfile` + `fsync` + `os.replace`) and process-safe locks.
- Queue claim is a real CAS (`QUEUED/PENDING → DOWNLOADING`), with owner-pid crash
  recovery.
- Gallery-dl subprocess isolation with credentials over stdin, 8 MB frame limit,
  bounded stderr drain, and process-tree termination on cancel.
- `@exclusive_destination` serializes per-output-dir cyberdrop transfers.
- Path containment + Windows device-name sanitization (`core/files.py`); ANSI
  scrubbing for remote titles (`core/progress.plain_text`).
- Secrets split out of `config.json`; no secrets are tracked in git (verified).
- 244 passing tests, including concurrency/cross-process/cancellation regressions.

---

## 4. Findings (ranked)

Severity is impact × likelihood in the live product. Line numbers refer to the current
working tree (including the uncommitted cyberdrop diff).

### P1 — Synchronous state I/O on the event loop (High, confirmed)

**Evidence**
- `core/dispatcher.py:99` calls `self.archive.get_by_url(...)` (sync SQLite) inside
  `async def _execute_item`; `:105,191,208,225,229` call `queue_manager.mark_status(...)`.
- `QueueManager.mark_status` is `@transaction` (`core/queue_manager.py:23-29`), which
  takes `file_lock` and **reloads the entire queue JSON**, mutates, and rewrites it
  (`:286-309`).
- `file_lock` busy-waits with `time.sleep(0.05)` for up to **30 s**
  (`core/storage.py:34-48`) while the event loop is blocked.
- The GUI does the same during settings save (`multi-dl-gui.py:1234-1251` via
  `ConfigManager.set → save`, `core/config.py:330-338,277-311`).

**Impact** — The app explicitly supports a CLI process and a GUI process sharing
`data/queue.json`. Under contention, one process holding the lock stalls every
concurrent download, all progress rendering, and the UI (the lock wait is a blocking
sleep, not an await). A large queue amplifies this because every transition rewrites
the whole file.

**Remediation** — Move hot-path state I/O off the loop: `await run_blocking(...)` for
`mark_status`/archive reads, or add async queue APIs built on `async_file_lock`.
Coalesce transitions and avoid whole-file reloads per state change. Add a test that
holds the queue lock and asserts other asyncio tasks keep progressing.
**Effort M · risk low-medium.**

### P2 — Clipboard watcher can run twice (High, confirmed)

**Evidence** — `multi-dl-gui.py:1332-1357`: the loop task handle is discarded
(`asyncio.create_task(...)` at `:1354`), each start clears the stop event (`:1353`) and
toggles `clipboard_watcher_running`; each loop constructs its own `ClipboardWatcher`.
Toggle OFF then ON inside the 0.4 s sleep: the old loop wakes to a cleared event and
keeps polling alongside the new loop. Both see the same copied URL and each call
`trigger_download` (`:1342`) → duplicate queue entries / re-download when archiving is
off. A stale loop's `finally` can also set the running flag to False while another
loop is alive.

**Remediation** — Keep one `watcher_task` + one `ClipboardWatcher`; on switch-off,
`cancel()` and `await` (bounded) before allowing a restart; make start idempotent.
Test: toggle off→on within the poll interval, assert exactly one loop.
**Effort S · risk low.**

### P3 — GUI settings save is a 13-step partial commit (Medium-High, confirmed)

**Evidence** — `multi-dl-gui.py:1234-1249` calls `config.set()` 13 times, then
`config.save()` at `:1251`. Every `set()` validates a candidate copy and immediately
calls `save()` (`core/config.py:330-338`), and `save()` re-reads both public and
secrets files under a lock and rewrites both (`:277-311`). If a later value fails
validation (e.g. malformed API ID), earlier values are already persisted while
`router`/`dispatcher` are never rebuilt (`:1252-1256` skipped) → half-applied config.

**Remediation** — Add `ConfigManager.update_many({path: value})` that builds one
candidate, validates once, applies, saves once; use it in the GUI, then rebuild the
router/dispatcher. Test: invalid last value leaves the file byte-identical.
**Effort S · risk low.**

### P4 — Status machine has no owner/transition table (Medium, confirmed)

**Evidence** — `core/queue_manager.py:195-209`: only transitions **into**
`DOWNLOADING` are rejected; `COMPLETED→FAILED`, `FAILED→QUEUED`, etc. are all legal.
`TaskStatus.PAUSED` (`core/models.py:18`) is never assigned anywhere. On load,
`TaskStatus(entry['status'])` (`:330`) raises for an unknown string; `_load_locked`
converts it to `ConfigError` (`:350-351`), and neither entry point catches `ConfigError`
(`multi-dl.py:1734`, `multi-dl-gui.py:183`), so a hand-edited/corrupt status value
prevents the app from starting until the JSON is fixed.

**Remediation** — One owner module (e.g. `core/status.py`) with an explicit transition
table and a total `transition(from, to) -> bool`; route `mark_status`, `retry_failed`,
and dispatcher writes through it. Tolerant load: unknown persisted status → `FAILED`
with `error_message="Unknown persisted status: …"` (app boots, item is visible and
retryable) or a documented fail-loud policy — product decision (§6). Remove `PAUSED`
or implement pause for real. Test: exhaustive enum pair matrix + unknown-status load.
**Effort M · risk medium (persisted-data semantics).**

### P5 — Failover exists twice; the backend copy is dead (Medium, confirmed)

**Evidence** — The dispatcher unconditionally sets `opts['_managed_failover'] = True`
(`core/dispatcher.py:83-86`). Every backend-level failover branch requires that flag
to be absent: `backends/cyberdrop_backend.py:438,760,786` and
`backends/gallerydl_backend.py:742,859`. The generic chain in
`core/dispatcher.py:144-180` is what actually runs on all live paths
(direct/batch/queue/GUI). Tests (`tests/test_cyberdrop.py:90-123,265-330`) therefore
validate code production never executes. Candidate selection is also impure (calls
`can_handle`), and the guard flags are stringly-typed option keys.

**Remediation** — Extract one pure `select_failover(failing_engine, url, backends,
config) -> Optional[Backend]` used by the dispatcher; have backends raise a typed
`FailoverEligible` signal instead of embedding failover. Delete the dead backend
branches and retarget their tests at the dispatcher path. If direct-API failover is a
supported contract, keep it behind an explicit typed flag and test both. Property
tests: never chain twice, respects `enable_failover_to_*`, never selects an unwilling
candidate.
**Effort M · risk medium (removes a non-live behaviour).**

### P6 — GUI can block on credential prompts (Medium, confirmed)

**Evidence** — `backends/telegram_backend.py:473-504` calls `input()` inside
`_ensure_client`, which is awaited directly on the event loop (`:533,650`). The shipped
GUI launchers (`multi-dl-gui.bat`, `multi-dl-gui.ps1`) keep a console TTY, so
`Style.is_interactive()` (`core/terminal.py:273-278`) is true. First-run Telegram
credentials can therefore freeze the GUI; TeraBox prompts (`terabox_backend.py:484`,
reached from `:716,840`) block a worker in an unseen console. Non-interactive contexts
already raise correctly — the capability is inferred from stdin rather than from the
actual run mode.

**Remediation** — Pass an explicit `interactive` capability from each entry point
(CLI interactive vs GUI vs watch vs worker) and disable prompts in GUI/worker contexts,
returning an actionable error instead. Never call `input()` from a coroutine on the
event loop. **Effort S-M · risk low-medium.**

### P7 — Cancellation can hang; anypic ignores it (Medium, confirmed)

**Evidence** — `core/workers.py:8-20`: on `CancelledError`, `run_blocking` sets
`cancel_event` then awaits the shielded thread **without a timeout**; the dispatcher
`finally` gathers active tasks without a timeout (`core/dispatcher.py:427-431`).
`backends/anypic_backend.py:244` passes `cancel_event=None`, so an anypic "stop"
cannot interrupt the pipeline and waits for the whole page to finish.

**Remediation** — Bounded join with a force-abandon path and a warning log; wire
anypic's cancel event through fetcher/downloader; have the UI show "stopping…" and
escalate. **Effort M · risk medium.**

### P8 — Config drift (Medium, confirmed)

**Evidence**
- `DEFAULT_SCHEMA["cyberdrop_dl"]` keys `max_simultaneous`, `use_domain_subfolders`,
  `include_audio/video/images` (`core/config.py:171-179`) are read **nowhere**; the
  backend reads different keys from `configs/cyberdrop-dl.json` (`subfolders`,
  `include_domain_in_subfolders`, `separate_posts`, `ignore_history`, …;
  `backends/cyberdrop_backend.py:482-504`). Users editing `config.json` get no effect.
- Engine limits are duplicated verbatim: `core/config.py:104-111` and
  `core/queue_manager.py:48-55`.
- Env credential maps exist 3× with drift: `core/config.py:449-455`,
  `core/config.py:632-648` (accepts legacy `TERABOX_NDUS`), `multi-dl.py:724-730`.
- `_load_modular_config` is copied 4× and behaves differently (cyberdrop fills only
  missing keys; the others also override `None`/`""`).

**Remediation** — One settings registry for engine names/limits/env aliases; delete
unused schema keys with a migration; generate example configs or add a drift test
(every schema key is read somewhere). Unify the modular-config merge semantics.
**Effort M · risk low.**

### P9 — No CI, no static checks, tests target dead paths (Medium, confirmed)

**Evidence** — No root `.github/workflows` (only vendored `tools/pot-provider`); no
`pyproject.toml`/ruff/mypy/tox/pre-commit; `requirements-dev.txt` is pytest only.
Gaps: unknown persisted status, watcher toggle lifecycle, live dispatcher failover
(tests hit backend-level dead code), two-process lock contention.

**Remediation** — Add a Windows CI job running the suite + ruff (baseline), plus the
new tests. Then add ratchets: status writes only in the owner module, magic option
keys via constants, `Any`/`except: pass` baselines that may only decrease.
**Effort S-M · risk low (CI workflow needs human approval).**

### P10 — Duplication (Low-Medium, confirmed)

- Dual-row batch renderer `_render` ×3 near-identical (~90-105 lines each):
  `backends/gallerydl_backend.py:392-497`, `terabox_backend.py:153-246`,
  `telegram_backend.py:188-281`; `_visible_len` byte-identical ×3. The gallery copy is
  **dormant** (child always passes a callback → `quiet=True`; stdout redirected).
- `_load_modular_config` ×4 (see P8); extension→`MediaType` maps ×2 with different
  extension lists; `format_bytes`/`format_dual_bytes` duplicated in
  `core/terminal.py` and `core/gui_tracker.py`; engine color maps duplicated in
  `core/terminal.py:187-196` and `multi-dl-gui.py:135-147`; CLI option-merge blocks ×4
  and the `no_sound` direct-`_data` hack ×5 in `multi-dl.py`.

**Remediation** — Extract `core/batch_render.py` (with the existing `str_width`),
`core/backend_config.py`, `core/media.py`, `core/formatting.py`; snapshot-test the
rendered output before/after; delete the dormant gallery renderer.
**Effort L · risk low-medium.**

### P11 — Archive SQLite not tuned (Low, confirmed)

`core/archive.py:53-61` uses plain `sqlite3.connect` (no WAL, no explicit
`busy_timeout`; Python default is 5 s). Contention surfaces as `database is locked`,
which the dispatcher converts to a deferred record (`dispatcher.py:197-206`) — safe but
avoidable. Set `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout`, and move calls off the
loop (ties to P1). **Effort S · risk low.**

### P12 — Silent failure swallowing (Low, confirmed)

69 `except Exception: … pass` blocks in first-party code. The flatten/dedupe helpers
(`cyberdrop_backend.py:344-418`) swallow failed moves, leaving files in `Loose Files/`
or a nested duplicate folder; the subsequent `rglob` still finds them, so the display
path/name can be wrong with no signal. Narrow catches and log at debug/warning for the
ones that can hide a wrong result. **Effort S · risk low.**

### P13 — Latent: dispatcher run-scoped state on the instance (Low, latent)

`_active_engine_counts` / `_active_domain_counts` / `_scheduler_limits` are assigned at
the start of each `run()` / `run_live_watcher()` (`dispatcher.py:336-337,505-507`), and
`run_live_watcher` resets `_engine_semaphores` (`:495`). Two overlapping runs on one
dispatcher would stomp each other. No live path does this today (GUI serializes via
`is_downloading`, which is set before the first await), so it is a design hazard, not a
current bug. Guard with an assertion or make the state run-local.
**Effort S · risk low.**

### Cleanups (verified safe to plan)

- Dead `update` argparse branch (`multi-dl.py:1547-1553`); user path is handled by the
  fast-path.
- Dead `cyberdrop_dl` schema keys (P8).
- Dead `PHASE_LABELS` (`core/progress.py:4`), stale anypic routing comment
  (`anypic_backend.py:10-12`), unused `PAUSED`.
- `_locks` registry never prunes (`core/storage.py:12`) — negligible in practice.
- GUI tracker slot ids grow unbounded, but `slots`/`history` are pruned — harmless.

---

## 5. User work-in-progress review (cyberdrop diff)

**Verified valid:** installed `cyberdrop-dl` is **10.17.3**, and `download --help`
lists both `--no-update-check` and `--min-free-space BYTESIZE`.

**Behaviour risk (needs sign-off):** the new gate
`if not new_files and not already_skipped:` (`cyberdrop_backend.py:759`) means
"exit 0, no new files" now triggers failover/raise instead of the previous
`all_skipped` success. Consequences:
- An already-complete album is safe only if stdout contains a line matching
  `"skipping"` + (`"hash"` or `"already"`) (`:726-729`). Engine log-format changes can
  silently turn a skip into a failure.
- If `already_skipped` was set earlier in the batch **and** any `ERROR`/`403`/`anti-bot`
  line appears, the code skips the zero-files failover and raises at `:805` without a
  backend-level fallback (the dispatcher may still fail over generically).
- `_clean_cyberdrop_error` (`:190-217`) identifies priority errors via
  `line.startswith("ERROR"/"CRITICAL")`; real 10.17.3 lines with timestamp/level prefixes
  may not match (unverified without a live failing run).

**Recommendation** — Add a dispatcher-level characterization test for the zero-files
path (the current new test calls the backend directly, which bypasses the dead
backend-failover branch). If possible, detect "all skipped" from structured state
(exit code + history DB) rather than substring sniffing, or treat `returncode == 0`
with no new files as `SKIPPED` and only fail over on a non-zero exit. Document the
intended policy in the decision log.

---

## 6. Decisions requiring human sign-off

1. **Unknown persisted status:** boot with the item marked `FAILED` (recoverable in-app)
   vs. keep the current fail-loud `ConfigError`. Recommendation: tolerant load + visible
   error.
2. **`PAUSED`:** implement pause/resume or remove the enum value.
3. **Zero-files cyberdrop policy:** keep "failover on any zero-file run" (current diff)
   or restore "treat as skipped unless the engine errored".
4. **Backend-level failover:** delete it (dispatcher is the only live path) or keep it as
   an explicit direct-API feature.
5. **CI workflow:** adding `.github/workflows` and any formal-verification toolchain is a
   process change that should be approved before merge.
6. **GUI prompt policy:** disable interactive credential prompts in GUI/worker contexts
   (recommended) and surface setup instructions instead.

---

## 7. Refuted candidates (record so they are not re-flagged)

| Candidate | Verdict | Why |
|-----------|---------|-----|
| Cyberdrop concurrent same-folder file attribution | Refuted | `@exclusive_destination` holds an OS lock on `output_dir` for the whole method (`cyberdrop_backend.py:38-49,420`), including before/after snapshots; `FileNotFoundError` at `:538` remains only an external-actor TOCTOU |
| Pending archive retried forever | Refuted | `retry_pending` calls `add_entry` with default `upsert=True` (`archive.py:147`, `:41-51`) |
| `update <engine>` ignores target for users | Refuted (dead branch) | Fast-path `multi-dl.py:1257-1287` maps targets; the argparse branch is unreachable |
| Uncaught `ValueError` on invalid queue status | Refuted (fail-loud) | Converted to `ConfigError` at `queue_manager.py:350-351`; still worth tolerant load (P4) |
| Watcher uses stale dispatcher closure | Refuted | Free variable is read at call time; rebinding at `multi-dl-gui.py:1256` takes effect. Narrow save-window race remains (P3/P2) |
| Two GUI downloads can start concurrently | Refuted | `is_downloading` is set before the first `await` (`multi-dl-gui.py:560-572`), so duplicate tasks serialize |
| Dispatcher counter stomping is currently reachable | Refuted (latent) | No live path overlaps two runs on one dispatcher |
| GUI tracker memory leak | Refuted | `slots` pruned to ~20, `history` capped at 100; only an int grows |

---

## 8. Proposed remediation waves

Each wave is a closed loop: characterize → extract/fix → migrate all callers → delete
replaced code → verify → independent read-only review → update the decision log.

### Wave 1 — async hygiene + lifecycle (safe, behavior-preserving)
- P1 minimal: run `mark_status` / archive reads through `run_blocking` (or async queue
  API); add lock-contention regression test.
- P2 watcher task handle + idempotent start/stop + test.
- P3 `ConfigManager.update_many` + GUI single-save + test.
- P12 targeted logging in flatten/dedupe.
- **Acceptance:** suite green; new tests; no CLI/output behavior change.

### Wave 2 — state ownership + failover + cancellation
- P4 `core/status.py` transition table + tolerant load (per §6.1/6.2).
- P5 pure failover selector; delete dead backend branches and retarget tests.
- P7 bounded worker join + anypic cancel wiring.
- P8 settings registry; delete dead schema keys; unified modular-config loader.
- P11 SQLite WAL/busy_timeout.
- **Acceptance:** exhaustive transition test; failover property tests; cancellation test
  with a stuck worker; net-negative LOC.

### Wave 3 — DRY, prompts, CI ratchets, formal tests
- P10 extract shared renderer/config/media/format primitives; delete dormant code.
- P6 explicit interactive capability.
- P9 CI (Windows) + ruff + ratchet scripts.
- Property/chaos suites (Hypothesis): status table, failover selection, error cleaner,
  archive upsert, watcher toggles, lock contention.
- **Acceptance:** duplicated blocks removed; ratchet baselines enforced; suite green on
  CI.

### Wave 4 — optional formal verification (only if approved)
- **TLA+**: `QueueClaim.tla` modeling `mark_status` CAS + `owner_pid` crash recovery
  across two processes; includes a `_Buggy_NoCAS.cfg` that must fail.
- **Lean 4** (optional): prove totality/terminal-state properties of the finite status
  transition table, generated from `core/status.py` with a drift check.
- Honest ROI note: an exhaustive Hypothesis test over 7 statuses already proves the
  table; Lean/TLA+ add CI-enforced artifacts and catch interleavings, but require
  pinned toolchains and workflow approval.

### Wave 1 outcome (2026-12-05)

Implemented and verified:
- **P1a** dispatcher queue/archive I/O moved through `run_blocking`; `_sync_pending_display`
  is async (`core/dispatcher.py`). Residual GUI handler I/O deferred (see §6/decision log).
- **P1b** cancellation during the claim write no longer strands an item: `pending_claim`
  hand-off ordering + `QueueManager.release_claim` (owner-checked).
- **P2** `ClipboardWatcherController` single-owner lifecycle; GUI awaits start/stop.
- **P3** `ConfigManager.update_many` one validation/save with memory rollback on save
  failure; GUI saves once and re-checks `is_downloading`.
- **P12 (targeted)** cyberdrop flatten/de-duplicate log `OSError` instead of swallowing it.

Verification: full suite **254 passed, 2 skipped in 41.16s**. An independent read-only
review of the wave found one major (claim-window cancellation) and two minor
(config save rollback, watcher start-during-stop) issues; all were fixed and covered by
new regression tests. A verification pass then requested three narrow follow-ups
(teardown ordering, secrets-file rollback, shutdown latch), now also fixed and tested.

Deferred to Wave 2: synchronous queue writes in GUI click handlers; a dedicated
state-I/O executor if profiling shows thread-pool contention.

### Wave 2 outcome (2026-12-05)

- **Status owner** (`core/status.py`): explicit transition table + tolerant persisted
  load; unknown/retired statuses become retryable `FAILED`; `PAUSED` removed.
- **Settings registry** (`core/settings.py`): canonical engine limits/aliases and
  credential env maps; dead `cyberdrop_dl` schema keys removed; shared
  `core/backend_config.py` replaces four drifted sandbox loaders.
- **Failover selector** (`core/failover.py`): dispatcher's live decision is pure and
  tested; backend-level direct-API branches remain for Wave 3 deletion.
- **Archive**: WAL + 15 s busy timeout, with graceful fallback when WAL is unavailable.
- **AnyPic cancellation**: event flows through Fetcher/probe/download phases; queued
  downloads and probes abort promptly and partial files are removed; the unbounded
  worker-join remains intentionally unchanged (join-before-release invariant).
- **GUI**: add/remove/retry/clear/start handlers and busy-branch enqueue use
  `run_blocking`; remove failures are surfaced. Stats/archive renders remain sync.

Verification: full suite **279 passed, 2 skipped in 41.85s**. Independent read-only
review found two majors (sandbox encoding crash; anypic probe phase uncancelled) and
four minor issues; all fixed. Follow-up coverage now includes UTF-16 sandbox handling,
pre-submit probe cancellation, and mid-chunk `.part` cleanup; in-flight engine retries
and an already-running Playwright render remain bounded by their own timeouts.

### Wave 3 outcome (2026-12-05)

- **DRY primitives:** shared `format_bytes`, dual-line batch renderer, media-type map;
  `_visible_len` delegates to `str_width`; four `no_sound` mutations collapsed.
- **Interactive capability:** `Style.set_interactive(False)` in the GUI prevents hidden
  console credential prompts from blocking the event loop or a worker.
- **GUI render I/O:** queue/archive stats and listing now use `run_blocking` at every
  call site.
- **Dead code:** `PHASE_LABELS` removed; the unreachable `update` argparse branch maps
  engines correctly.
- **Process gates:** Windows CI workflow, ruff configuration, architecture ratchet
  baseline (`Any`, silent excepts, direct status writes, ruff count), and Hypothesis
  property tests for status/failover/error-cleaner/path invariants.

Verification: full suite **299 passed, 2 skipped in 57.97s**; ratchet gate passes
(Any 125, silent excepts 57, status writes 0, ruff 94). The 4 PEP 701 f-strings were
rewritten and `ruff --target-version py310 --select E9` passes, so the 3.10 CI pin is
consistent with the code.

### Wave 4 outcome (2026-12-05)

- **Cyberdrop zero-file outcome:** clean exit + no files → `SKIPPED`; engine error →
  failover/failure. This removes the failure mode where a fully-downloaded album with a
  stray `ERROR` line was reported failed.
- **Fallback DRY:** the three cyberdrop→gallery blocks share one helper with consistent
  guards; direct-API behavior retained.
- **Cancellation audit:** TeraBox's cooperative cancel checks were already present;
  all engines now cancel cooperatively. The unbounded join stays deliberate.
- **Claim ownership:** regression test proves `release_claim` ignores a live foreign PID.

Verification: **299 passed, 2 skipped** in the local suite; ratchet OK. CI is green on
Python 3.10 (Windows, run 47548865175).

### Wave 5 outcome (2026-12-05)

- **Shutdown watchdog:** `run_blocking` logs "worker still stopping after Ns" while it
  waits for a cancelled thread; it never abandons the worker, preserving the
  join-before-release invariant. Tests cover slow-join warning and fast-join silence.
- **Formal model:** `formal/QueueClaim.tla` models claim CAS, owner-checked release,
  dead-owner recovery, and retry with two processes. TLC locally (v1.6/Java 8) verified:
  Fixed passes; `Buggy_NoCAS` fails with `SingleActiveDownload`;
  `Buggy_ReleaseWithoutOwnerCheck` fails with `NoDownloadOutsideDownloading`. CI runs
  both configs on TLC 1.8 (SHA-256 pinned) and requires the negative results. Lean is
  deliberately skipped (the six-state table is already exhaustively tested; rationale
  in `formal/README.md`).
- **GUI polish / CI hygiene:** archive search/filter is debounced 200 ms (generation
  guard still prevents stale renders); GitHub Actions bumped to checkout v7,
  setup-python v7, setup-java v6.

Verification: **301 passed, 2 skipped** locally; ratchet OK; py310 syntax clean.

### Wave 6 outcome (2026-12-06)

- **GUI Stop:** a Stop button cancels the active batch, shows "Stopping…", and the
  dispatcher requeues interrupted items (`Interrupted; ready to resume`). The next
  Start resumes them; no restart needed.
- **URL ingestion guard:** `core/url_guard.py` allows only `http`/`https`/`tg` and
  blocks loopback/private/link-local/reserved literal addresses and localhost names.
  Applied at queue ingestion (CLI, GUI, clipboard watcher, dispatcher)
  with `network.allow_private_hosts` as the explicit LAN opt-in. DNS names that resolve
  privately and redirects remain a documented residual (best-effort ingestion guard).
- **Disk preflight:** `general.min_free_space_mb` (default 500, `0` disables) is checked
  off-loop before every task; a low-disk condition fails the item with a clear message
  instead of filling the volume.
- **Ruff baseline:** intentional late imports in entry points/backends are exempted
  per-file (E402), tightening the ratchet from 94 to **41**.

Verification: **323 passed, 2 skipped** locally; ratchet OK; TLA+ CI job unchanged.

### Explicit non-goals
- No directory renames, no over-abstraction of semantically different backends (e.g.
  Telegram/terabox files are not interchangeable), no rewriting working engine adapters.

---

## 9. Verification appendix

**Commands run**
```
git log --oneline -5                      # HEAD f0b0215
git status --short                        # 2 modified files (user WIP), untouched
.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider
    -> 244 passed, 2 skipped in 62.36s
cyberdrop-dl --version                    -> 10.17.3
cyberdrop-dl download --help              -> lists --no-update-check,
                                             --min-free-space BYTESIZE
git check-ignore -v config.secrets.json .env telegram_dl_session.session
    -> all ignored (no secrets tracked)
```

**Metrics**
| Metric | Value |
|--------|-------|
| First-party Python | 42 files, 13,495 physical LOC |
| `Any` occurrences | 118 across 19 first-party files |
| `except Exception: … pass` blocks | 69 |
| Tests | 26 files, ~4,300 LOC; 244 passed / 2 skipped |
| Project CI / lint / typecheck | none (vendored workflows only) |
| Duplicated batch renderers | 3 × ~90-105 LOC |
| Dead backend failover branches | 5 (cyberdrop ×3, gallery-dl ×2) |
| Full config rewrite cycles per GUI settings save | ~14 |

**Not verified (needs runtime/engine context)**
- Real cyberdrop-dl 10.17.3 log prefix format (whether `_clean_cyberdrop_error` keeps
  the real error line).
- Intent of the new zero-files cyberdrop policy.
- Live two-process lock contention timing on this machine.
- OS-lock behavior on network/exotic filesystems.
- Packaged/`pythonw` GUI launch (whether stdin is always non-TTY).
