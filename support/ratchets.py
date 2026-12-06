"""Architecture ratchets for MULTI_DOWNLOADER.

Metrics that may only stay flat or go down. CI runs this script and fails when a
count exceeds the baseline. Update the baseline (only downward, on purpose) with:

    python support/ratchets.py --update
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = Path(__file__).with_name("ratchet-baseline.json")
STATUS_OWNER_FILES = {"queue_manager.py", "status.py", "models.py"}


def first_party_files() -> list[Path]:
    files = [ROOT / "multi-dl.py", ROOT / "multi-dl-gui.py"]
    for directory in ("core", "backends"):
        files.extend(sorted((ROOT / directory).glob("*.py")))
    return [f for f in files if f.exists()]


def count_regex(pattern: str, flags: int = 0, skip: set[str] = frozenset()) -> int:
    total = 0
    for path in first_party_files():
        if path.name in skip:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        total += len(re.findall(pattern, text, flags))
    return total


def ruff_violation_count() -> int | None:
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "--output-format=json", "--exit-zero", "."],
            cwd=str(ROOT), capture_output=True, text=True, check=True,
        )
    except Exception:
        return None  # ruff not installed: skip rather than fail
    try:
        return len(json.loads(proc.stdout or "[]"))
    except json.JSONDecodeError:
        return None


def collect_metrics() -> dict[str, int | None]:
    return {
        "any_annotations": count_regex(r"\bAny\b"),
        "except_exception_pass": count_regex(
            r"except\s+Exception\s*:\s*\n\s*pass\s*(?:#.*)?\s*\n"
        ),
        "direct_status_writes_outside_owner": count_regex(
            r"\.status\s*=\s*TaskStatus\.", skip=STATUS_OWNER_FILES
        ),
        "ruff_violations": ruff_violation_count(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true",
                        help="rewrite the baseline file with the current metrics")
    parser.add_argument("--allow-missing-ruff", action="store_true",
                        help="skip the ruff metric instead of failing when ruff is unavailable")
    args = parser.parse_args()

    current = collect_metrics()
    if args.update:
        missing = [name for name, value in current.items() if value is None]
        if missing:
            # Never write a null baseline: that would fail every later run.
            if BASELINE_PATH.exists():
                existing = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
                for name in missing:
                    if existing.get(name) is not None and (args.allow_missing_ruff or name != "ruff_violations"):
                        current[name] = existing[name]
            unresolved = [name for name, value in current.items() if value is None]
            if unresolved:
                print(f"refusing to update baseline; unavailable: {', '.join(unresolved)}")
                return 1
        BASELINE_PATH.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"baseline updated: {current}")
        return 0

    if not BASELINE_PATH.exists():
        print(f"no baseline at {BASELINE_PATH}; run with --update to create one")
        return 1

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    failures = []
    for metric, value in sorted(current.items()):
        if value is None:
            # Fail closed by default; local runs may opt out if ruff is absent.
            if args.allow_missing_ruff and metric == "ruff_violations":
                print(f"  {metric}: skipped (tool unavailable)")
                continue
            print(f"  {metric}: unavailable")
            failures.append(metric)
            continue
        allowed = baseline.get(metric)
        if allowed is None:
            print(f"  {metric}: {value} (no baseline entry; treat as new)")
            failures.append(metric)
            continue
        status = "ok" if value <= allowed else "EXCEEDED"
        if value > allowed:
            failures.append(metric)
        print(f"  {metric}: {value} (baseline {allowed}) {status}")
        if value < allowed:
            print(f"    improved — consider `python support/ratchets.py --update`")

    if failures:
        print("\nratchet failure: " + ", ".join(failures))
        return 1
    print("\nratchet OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
