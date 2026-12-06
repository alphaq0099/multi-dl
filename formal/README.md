# Formal models

## QueueClaim.tla — queue claim / crash recovery

`Models: core/queue_manager.py, core/status.py, core/dispatcher.py` (declared in the
spec header).

It models the persisted claim protocol: claim CAS (`mark_status(item, DOWNLOADING)`),
owner-checked release (`release_claim`), dead-owner recovery (`_load_locked`), and
`retry_failed`. Two processes plus crash/recovery interleavings are explored.

Narrowing assumption (documented honestly): in production, `mark_status` runs under
the queue file lock, so the check-and-set is atomic; the spec therefore models `Claim`
as one atomic action. The Buggy configs do not model a production behaviour — they
model specific regressions and are required to fail:

| Config | Models | Must fail with |
|---|---|---|
| `QueueClaim_Fixed.cfg` | production (CAS + owner check + recovery) | — (must pass) |
| `QueueClaim_Buggy_NoCAS.cfg` | `mark_status` loses the QUEUED/PENDING CAS guard | `SingleActiveDownload` |
| `QueueClaim_Buggy_ReleaseWithoutOwnerCheck.cfg` | `release_claim` skips the owner comparison | `NoDownloadOutsideDownloading` |

Both negative configs cite the guard they protect and the regression test that pins
the same behaviour in Python.

## Running locally

```
# any Java 8+ with TLC 1.6, or Java 11+ with TLC 1.7/1.8
java -cp tla2tools.jar tlc2.TLC -config QueueClaim_Fixed.cfg QueueClaim.tla
java -cp tla2tools.jar tlc2.TLC -config QueueClaim_Buggy_NoCAS.cfg QueueClaim.tla
```

CI (`formal` job) downloads `tla2tools` v1.8.0 pinned by SHA-256 and requires:
the Fixed model to produce no errors, and each Buggy model to violate its cited
invariant. Upstream replaced the v1.8.0 release asset on 2026-12-06, so the pinned
digest was refreshed then; if the asset changes again, CI fails loudly at the
checksum step rather than running an unverified jar.

## Why no Lean artifact

The status table has six states; `tests/test_status.py` already checks the full
transition matrix exhaustively and `tests/test_properties.py` re-checks it with
randomized inputs. A Lean proof would duplicate that guarantee at the cost of a pinned
toolchain and a table-export/drift pipeline. Add it only if the table grows or an
external contract requires a machine-checked artifact.
