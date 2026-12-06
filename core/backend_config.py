"""Shared loader for per-engine JSON sandboxes under ``configs/``.

Each backend used to carry its own near-identical loader with subtly different
merge rules (some filled missing keys only, others also replaced empty values).
This module makes the policy explicit and logs unreadable files instead of
silently ignoring them.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, MutableMapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)


def load_modular_config(
    config: MutableMapping[str, Any],
    default_path: str,
    *,
    override_empty: bool = True,
    label: str = "backend",
) -> None:
    """Merge ``configs/<engine>.json`` into *config*.

    Keys already present in *config* win unless *override_empty* is true and the
    current value is ``None``/``""``. ``//`` comment keys are ignored.
    """
    raw_path = config.get("config_file", default_path)
    path = Path(str(raw_path))
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # ValueError covers JSONDecodeError and UnicodeDecodeError (UTF-16/partially
        # written files are common when users edit JSON on Windows).
        logger.warning("Could not read %s config %s: %s", label, path, exc)
        return
    if not isinstance(data, dict):
        logger.warning("%s config %s must contain a JSON object", label, path)
        return
    for key, value in data.items():
        if key.startswith("//"):
            continue
        if key not in config or (override_empty and config[key] in (None, "")):
            config[key] = value
