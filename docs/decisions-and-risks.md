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

## 2. Pure structural / DRY cleanups (behavior-preserving)

### Wave 1 (2026-12-05)
- Single `update_many` write path for config (GUI went from ~14 full read/write cycles
  to one).
- Single-owner watcher lifecycle replaces ad-hoc task/event flags.
- `QueueManager.release_claim` centralizes claim rollback.

Planned (Wave 2/3):
- Single failover selector; delete 5 dead backend-level failover branches.
- Shared `_load_modular_config`, batch renderer, `_visible_len`, media-type map.
- Remove dead `cyberdrop_dl` schema keys, dead `update` argparse branch, dead
  `PHASE_LABELS`, unused `PAUSED`, dormant gallery renderer if safe.
- Settings registry for engine limits/env aliases.

## 3. Ambiguous behavior changes / deferred (need sign-off)

| Item | Question | Default proposal | Status |
|------|----------|------------------|--------|
| Unknown persisted queue status | Boot with item `FAILED` (recoverable) vs fail-loud `ConfigError` | Tolerant load + visible error | open |
| `TaskStatus.PAUSED` | Implement pause/resume vs remove enum value | Remove (never assigned) | open |
| Cyberdrop zero-files policy (user WIP diff) | Failover/raise on any zero-file run vs treat as `SKIPPED` unless non-zero exit | Keep behavior but add dispatcher-level test + structured skip detection | open |
| Backend-level failover | Delete (dispatcher is the only live path) vs keep as explicit direct-API feature | Delete dead branches; add typed direct-API option only if needed | open |
| CI workflow + formal toolchain | Add `.github/workflows` (pytest/ruff, later TLA+/Lean) | Add Windows CI after approval | open |
| GUI interactive prompts | Disable credential `input()` in GUI/worker contexts | Disable + actionable setup error | open |
| `domain_limits.max_per_domain` | Schema default 1 vs local `config.json` 3; same-host cyberdrop tasks serialize on the destination lock while holding scheduler slots | Document lock behavior; consider counting lock wait as blocked | open |

### Deferred from Wave 1 review
| Item | Why deferred | Proposal |
|------|--------------|----------|
| GUI queue handlers still do sync queue-file I/O (`add_batch`, `remove`, `clear`, `list_all`, `count_remaining` in `multi-dl-gui.py`) | Separate from dispatcher hot path; handlers need conversion to async + `run_blocking` | Wave 2: route through `run_blocking` or an async queue facade |
| Thread-pool sharing between downloads and state I/O | Default executor is shared; no starvation observed at current limits | Wave 2: dedicated 1-2 thread executor for queue/archive if profiling shows contention |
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
