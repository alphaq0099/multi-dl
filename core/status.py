"""Single owner of queue-status semantics.

Every persisted status transition is declared here. ``QueueManager`` routes
mutations through ``mark_status`` / ``retry_failed`` / ``release_claim``, and
those methods consult this table; no other module writes a status directly.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Optional

from core.models import TaskStatus

# Legal target states for each current state.
_TRANSITIONS: Dict[TaskStatus, FrozenSet[TaskStatus]] = {
    TaskStatus.PENDING: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.DOWNLOADING,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.SKIPPED,
    }),
    TaskStatus.QUEUED: frozenset({
        TaskStatus.DOWNLOADING,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.SKIPPED,
    }),
    TaskStatus.DOWNLOADING: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.SKIPPED,
    }),
    # Terminal states. A retry creates QUEUED from FAILED/SKIPPED; COMPLETED is final.
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.QUEUED}),
    TaskStatus.SKIPPED: frozenset({TaskStatus.QUEUED}),
}


def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    """True when *target* is a legal next state from *current*."""
    return target in _TRANSITIONS.get(current, frozenset())


def allowed_targets(current: TaskStatus) -> FrozenSet[TaskStatus]:
    """Read-only view of the legal targets for *current* (used by tests/tools)."""
    return _TRANSITIONS.get(current, frozenset())


def is_terminal(status: TaskStatus) -> bool:
    """True when a status has no legal outgoing transition."""
    return not _TRANSITIONS.get(status, frozenset())


def parse_status(value: object) -> Optional[TaskStatus]:
    """Parse a persisted status value, tolerating case/whitespace drift.

    Returns ``None`` for values this version does not know (including the retired
    ``paused`` value), so the caller can quarantine the item instead of aborting
    the whole queue load.
    """
    if isinstance(value, TaskStatus):
        return value
    if value is None:
        return None
    try:
        return TaskStatus(str(value).strip().lower())
    except ValueError:
        return None
