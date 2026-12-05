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
- **GUI handler I/O.** Add/remove/retry/clear/start handlers and the busy-branch enqueue
  now use `run_blocking`; remove errors are surfaced. Stats/archive renders still read
  synchronously (deferred).

Verification: full suite **279 passed, 2 skipped in 41.85s**.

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

Verification: full suite **296 passed, 2 skipped in 50.19s**; ratchet baseline
tightened to Any 125 / silent excepts 57 / direct status writes 0 / ruff 94 (from 108).

Planned (Wave 4):
- Delete 5 backend-level failover branches (needs explicit sign-off) or keep behind a
  typed direct-API option.
- Bounded worker join (needs per-run ownership redesign).
- Remaining GUI render polish; optional TLA+/Lean artifacts.

## 3. Ambiguous behavior changes / deferred (need sign-off)

| Item | Question | Default proposal | Status |
|------|----------|------------------|--------|
| Unknown persisted queue status | Boot with item `FAILED` (recoverable) vs fail-loud `ConfigError` | Tolerant load + visible error | done (Wave 2) |
| `TaskStatus.PAUSED` | Implement pause/resume vs remove enum value | Remove (never assigned) | done (Wave 2) |
| Cyberdrop zero-files policy (user WIP diff) | Failover/raise on any zero-file run vs treat as `SKIPPED` unless non-zero exit | Keep behavior but add dispatcher-level test + structured skip detection | open |
| Backend-level failover | Delete (dispatcher is the only live path) vs keep as explicit direct-API feature | Delete dead branches; add typed direct-API option only if needed | open |
| CI workflow + formal toolchain | Add `.github/workflows` (pytest/ruff, later TLA+/Lean) | Add Windows CI after approval | open |
| GUI interactive prompts | Disable credential `input()` in GUI/worker contexts | Disable + actionable setup error | done (Wave 3: `Style.set_interactive(False)` in GUI) |
| `domain_limits.max_per_domain` | Schema default 1 vs local `config.json` 3; same-host cyberdrop tasks serialize on the destination lock while holding scheduler slots | Document lock behavior; consider counting lock wait as blocked | open |

### Deferred from Wave 1 review
| Item | Why deferred | Proposal |
|------|--------------|----------|
| GUI stats/archive renders still do sync queue/SQLite reads (`update_queue_stats_ui`, `update_archive_table_ui`) | Lower-frequency UI paths; handlers now off-loop | Wave 3: async render pass or cached snapshots |
| Thread-pool sharing between downloads and state I/O | Default executor is shared; no starvation observed at current limits | Wave 3: dedicated 1-2 thread executor for queue/archive if profiling shows contention |
| Backend-level failover branches (cyberdrop ×3, gallery ×2) | Explicitly supported direct-API behavior; dead under the dispatcher | Wave 3: delete and retarget tests at the dispatcher, or keep behind a typed option |
| Bounded worker join in `run_blocking` | Force-abandon would break the join-before-release lock invariant | Needs a per-backend cancellation/ownership redesign; anypic now cancels cooperatively |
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
