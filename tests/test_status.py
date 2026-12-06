"""Status-machine invariants: explicit transitions and tolerant persisted load."""

import json
from datetime import datetime, timezone

import pytest

from core.models import TaskStatus
from core.queue_manager import QueueManager
from core import status as status_owner


ALL = list(TaskStatus)
EXPECTED = {
    TaskStatus.PENDING: {
        TaskStatus.QUEUED, TaskStatus.DOWNLOADING, TaskStatus.COMPLETED,
        TaskStatus.FAILED, TaskStatus.SKIPPED,
    },
    TaskStatus.QUEUED: {
        TaskStatus.DOWNLOADING, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.SKIPPED,
    },
    TaskStatus.DOWNLOADING: {
        TaskStatus.QUEUED, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.SKIPPED,
    },
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: {TaskStatus.QUEUED},
    TaskStatus.SKIPPED: {TaskStatus.QUEUED},
}


def test_transition_table_is_explicit_and_terminal_states_are_final():
    for current in ALL:
        expected = EXPECTED[current]
        actual = set(status_owner.allowed_targets(current))
        assert actual == expected, f"unexpected transitions from {current}"
        assert status_owner.is_terminal(current) is (len(expected) == 0)
        for target in ALL:
            assert status_owner.can_transition(current, target) is (target in expected)


@pytest.mark.parametrize("raw,expected", [
    (TaskStatus.QUEUED, TaskStatus.QUEUED),
    ("queued", TaskStatus.QUEUED),
    (" Downloading ", TaskStatus.DOWNLOADING),
    ("COMPLETED", TaskStatus.COMPLETED),
    ("paused", None),
    ("", None),
    (None, None),
    (123, None),
])
def test_parse_status_tolerates_drift_and_quarantines_unknown(raw, expected):
    assert status_owner.parse_status(raw) is expected


def test_unknown_persisted_status_loads_as_retryable_failure(tmp_path):
    queue_file = tmp_path / "queue.json"
    queue_file.write_text(json.dumps([{
        "id": "item-1",
        "url": "https://example.com/a.mp4",
        "backend": "yt-dlp",
        "priority": 0,
        "options": {},
        "status": "paused",
        "added_at": datetime.now(timezone.utc).isoformat(),
    }]), encoding="utf-8")

    queue = QueueManager(queue_file)
    item = queue.get_item("item-1")
    assert item is not None
    assert item.status == TaskStatus.FAILED
    assert "Unknown persisted status" in (item.error_message or "")
    # The tolerant load repairs the file so the next launch is clean.
    persisted = json.loads(queue_file.read_text(encoding="utf-8"))
    assert persisted[0]["status"] == TaskStatus.FAILED.value


def test_mark_status_rejects_illegal_transitions(tmp_path):
    queue = QueueManager(tmp_path / "queue.json")
    item = queue.add("https://example.com/a.mp4", backend="yt-dlp")

    assert queue.mark_status(item.id, TaskStatus.COMPLETED) is True
    assert queue.mark_status(item.id, TaskStatus.FAILED) is False
    assert queue.mark_status(item.id, TaskStatus.DOWNLOADING) is False
    assert queue.get_item(item.id).status == TaskStatus.COMPLETED

    retried = queue.add("https://example.com/b.mp4", backend="yt-dlp")
    assert queue.mark_status(retried.id, TaskStatus.DOWNLOADING) is True
    assert queue.mark_status(retried.id, TaskStatus.QUEUED) is True
    assert queue.mark_status(retried.id, TaskStatus.DOWNLOADING) is True
    assert queue.mark_status(retried.id, TaskStatus.COMPLETED) is True
