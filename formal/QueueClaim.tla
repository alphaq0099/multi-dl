--------------------------- MODULE QueueClaim ---------------------------
(*
 Models: core/queue_manager.py, core/status.py, core/dispatcher.py

 Formal model of the persisted queue claim protocol:

   - Claim        ~ QueueManager.mark_status(item, DOWNLOADING): a CAS that is
                   atomic in production because mark_status runs under the
                   queue file lock (narrowing assumption, documented in the
                   project decision log). The UseCAS constant lets a Buggy
                   config model the regression "CAS check removed".
   - Release      ~ QueueManager.release_claim(item): requeues only when this
                   process owns the claim. CheckReleaseOwner = FALSE models the
                   regression "owner check removed" (another process steals a
                   live claim).
   - RecoverDead  ~ _load_locked crash recovery: a DOWNLOADING item whose owner
                   PID is dead is requeued on the next load.
   - Retry        ~ retry_failed: FAILED -> QUEUED.

 Invariants:
   TypeOK                  - basic well-formedness
   SingleActiveDownload    - at most one process actively downloads the item
   NoDownloadOutsideDownloading - a worker may run only while status=DOWNLOADING
   OwnerMatches            - whoever owns the claim is the worker running it
*)
EXTENDS Naturals

CONSTANTS
  \* TRUE  = production behaviour (claim requires status = "QUEUED")
  \* FALSE = regression: claim allowed from any non-terminal status (no CAS)
  UseCAS,

  \* TRUE  = production behaviour (release only by the owning process)
  \* FALSE = regression: release ignores the owner and requeues a live claim
  CheckReleaseOwner,

  \* TRUE  = production behaviour (dead owners are recovered on next load)
  RecoverOnLoad

VARIABLES
  \* one of "QUEUED", "DOWNLOADING", "COMPLETED", "FAILED"
  status,
  \* owning process id, 0 = unowned
  owner,
  \* per process: currently inside the download worker
  downloading,
  \* per process: crashed (PID no longer alive)
  alive

P == {1, 2}
vars == <<status, owner, downloading, alive>>

Init ==
  /\ status = "QUEUED"
  /\ owner = 0
  /\ downloading = [p \in P |-> FALSE]
  /\ alive = [p \in P |-> TRUE]

CanClaim == IF UseCAS THEN status = "QUEUED" ELSE status # "COMPLETED"

Claim(p) ==
  /\ alive[p]
  /\ CanClaim
  /\ status' = "DOWNLOADING"
  /\ owner' = p
  /\ downloading' = [downloading EXCEPT ![p] = TRUE]
  /\ UNCHANGED alive

Finish(p, s) ==
  /\ alive[p]
  /\ status = "DOWNLOADING"
  /\ owner = p
  /\ s \in {"COMPLETED", "FAILED"}
  /\ status' = s
  /\ owner' = 0
  /\ downloading' = [downloading EXCEPT ![p] = FALSE]
  /\ UNCHANGED alive

Release(p) ==
  /\ alive[p]
  /\ status = "DOWNLOADING"
  /\ (CheckReleaseOwner => owner = p)
  /\ status' = "QUEUED"
  /\ owner' = 0
  /\ downloading' = [downloading EXCEPT ![p] = FALSE]
  /\ UNCHANGED alive

Crash(p) ==
  /\ alive[p]
  /\ alive' = [alive EXCEPT ![p] = FALSE]
  /\ UNCHANGED <<status, owner, downloading>>

RecoverDeadOwner ==
  /\ RecoverOnLoad
  /\ status = "DOWNLOADING"
  /\ owner # 0
  /\ ~alive[owner]
  /\ status' = "QUEUED"
  /\ owner' = 0
  /\ downloading' = [downloading EXCEPT ![owner] = FALSE]
  /\ UNCHANGED alive

Retry ==
  /\ status = "FAILED"
  /\ status' = "QUEUED"
  /\ UNCHANGED <<owner, downloading, alive>>

NoOp == UNCHANGED vars

Next ==
  \/ \E p \in P : Claim(p) \/ Release(p) \/ Crash(p)
  \/ \E p \in P : Finish(p, "COMPLETED") \/ Finish(p, "FAILED")
  \/ RecoverDeadOwner
  \/ Retry
  \/ NoOp

Spec == Init /\ [][Next]_vars

\* ------------------------------ invariants ------------------------------

TypeOK ==
  /\ status \in {"QUEUED", "DOWNLOADING", "COMPLETED", "FAILED"}
  /\ owner \in {0} \cup P
  /\ downloading \in [P -> BOOLEAN]
  /\ alive \in [P -> BOOLEAN]

SingleActiveDownload == ~(downloading[1] /\ downloading[2])

NoDownloadOutsideDownloading ==
  (downloading[1] \/ downloading[2]) => status = "DOWNLOADING"

OwnerMatches == owner # 0 => downloading[owner]

=============================================================================
