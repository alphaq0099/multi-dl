"""Property-based invariants over pure domain logic (Hypothesis)."""

from types import SimpleNamespace

from hypothesis import given, settings
from hypothesis import strategies as st

from core import status as status_owner
from core.failover import FAILOVER_CHAIN, choose_failover
from core.files import safe_name
from core.models import TaskStatus

ALL_STATUSES = list(TaskStatus)
EXPECTED_TRANSITIONS = {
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


@given(
    current=st.sampled_from(ALL_STATUSES),
    target=st.sampled_from(ALL_STATUSES),
)
def test_transition_table_matches_allowed_targets(current, target):
    assert status_owner.can_transition(current, target) == (target in EXPECTED_TRANSITIONS[current])


@given(status=st.sampled_from(ALL_STATUSES), text_=st.text(max_size=8))
def test_parse_status_roundtrips_known_values_and_rejects_junk(status, text_):
    # Any known value (any casing/whitespace drift) parses back to itself…
    assert status_owner.parse_status(status) is status
    assert status_owner.parse_status(status.value) is status
    assert status_owner.parse_status(f"  {status.value.upper()}  ") is status
    # …and junk never fabricates a status.
    junk = text_ + "\x00"
    assert status_owner.parse_status(junk) is None


@given(
    url=st.text(min_size=0, max_size=120),
    enabled=st.booleans(),
    willing=st.booleans(),
    failing=st.sampled_from(sorted(FAILOVER_CHAIN)),
)
def test_failover_never_returns_the_failing_engine_and_is_deterministic(url, enabled, willing, failing):
    backends = {
        name: SimpleNamespace(name=name, can_handle=lambda u: willing)
        for name in ("cyberdrop-dl", "gallery-dl", "anypic-dl", "yt-dlp")
    }
    backend_config = {
        "enable_failover_to_cyberdrop": enabled,
        "enable_failover_to_gallerydl": enabled,
        "enable_failover_to_anypic": enabled,
    }

    first = choose_failover(failing, url, backends, backend_config)
    second = choose_failover(failing, url, backends, backend_config)

    assert first is second
    assert first is None or first.name != failing
    assert first is None or first.name in FAILOVER_CHAIN[failing]


@settings(deadline=None)
@given(st.lists(
    st.text(alphabet=st.characters(blacklist_characters="\r\n"), max_size=200),
    max_size=60,
))
def test_clean_cyberdrop_error_is_bounded_and_idempotent(lines):
    from backends.cyberdrop_backend import _clean_cyberdrop_error

    cleaned = _clean_cyberdrop_error(lines)

    assert isinstance(cleaned, str) and cleaned
    assert cleaned.count("\n") <= 4  # at most five input lines retained
    # Cleaning the already-cleaned output must not change it. Use "\n" (the
    # cleaner's own join separator); splitlines() would also split Unicode
    # separators that can legitimately appear inside a single subprocess line.
    assert _clean_cyberdrop_error(cleaned.split("\n")) == cleaned


@given(st.text(max_size=120))
def test_safe_name_is_windows_safe(value):
    name = safe_name(value)
    assert name
    assert not any(ch in name for ch in '<>:"/\\|?*')
    assert name == name.rstrip(". ")
    assert name not in (".", "..")
    assert len(name) <= 200
