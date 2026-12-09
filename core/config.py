"""
Configuration manager for MULTI_DOWNLOADER.
Handles loading, defaults fallback, deep-merge migrations, saving,
dot-notation access, type coercion, and per-backend isolation.
"""

import copy
import json
import logging
import math
from pathlib import Path
import shutil
from typing import Any, Dict, Optional, Set

from core.exceptions import ConfigError
from core import settings
from core.storage import atomic_json_write, atomic_text_write, file_lock

logger = logging.getLogger(__name__)


def coerce_value(val: Any) -> Any:
    """
    Intelligently coerces string representation of settings into typed Python values.
    Supports booleans, integers, floats, nulls, JSON arrays/objects, or clean strings.
    """
    if not isinstance(val, str):
        return val

    cleaned = val.strip()
    lower = cleaned.lower()

    if lower in ("true", "yes", "on"):
        return True
    if lower in ("false", "no", "off"):
        return False
    if lower in ("null", "none", "nil"):
        return None

    # Try integer
    try:
        return int(cleaned)
    except ValueError:
        pass

    # Try float
    try:
        return float(cleaned)
    except ValueError:
        pass

    # Try JSON (for arrays or dicts like ["photo", "video"])
    if (cleaned.startswith("[") and cleaned.endswith("]")) or (cleaned.startswith("{") and cleaned.endswith("}")):
        try:
            return json.loads(cleaned)
        except Exception:
            pass

    # Return string without surrounding quotes if any
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (cleaned.startswith("'") and cleaned.endswith("'")):
        return cleaned[1:-1]

    return cleaned


def _deep_merge(target: Dict[str, Any], default: Dict[str, Any]) -> bool:
    """
    Recursively merges missing keys from default into target dictionary.
    Returns True if target was modified, False otherwise.
    Never overwrites existing values in target.
    """
    modified = False
    for k, v in default.items():
        if k not in target:
            target[k] = copy.deepcopy(v)
            modified = True
        elif isinstance(v, dict) and isinstance(target.get(k), dict):
            if _deep_merge(target[k], v):
                modified = True
    return modified


class ConfigManager:
    """Manages application-wide configuration with schema validation and per-backend isolation."""

    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"

    DEFAULT_SCHEMA: Dict[str, Any] = {
        "version": "4.9.0",
        "general": {
            "download_dir": "downloads",
            "concurrent_downloads": 3,
            "organize_by_backend": True,
            "organize_by_site": True,
            "auto_detect_backend": True,
            "default_interface": "cli",
            "retry_failed_attempts": 3,
            "notifications": True,
            "play_sound": True,
            "notification_timeout": 4,
            "min_free_space_mb": 500,
        },
        "network": {
            "proxy": None,
            "rate_limit": None,
            "timeout": 30,
            "user_agent": None,
            "allow_private_hosts": False,
        },
        "engine_limits": dict(settings.ENGINE_LIMITS),
        "domain_limits": {
            "max_per_domain": 1,
            "enabled": True,
        },
        "archive": {
            "enabled": True,
            "db_path": "data/archive.db",
            "dedup_by_url": True,
            "dedup_by_hash": False,
            "verify_file_exists": True,
        },
        "yt_dlp": {
            "format": "bestvideo*+bestaudio/best",
            "preferred_resolution": "best",
            "merge_output_format": "mp4",
            "impersonate": None,
            "cookies_from_browser": None,
            "fallback_browser_cookies": "firefox",
            "rate_limit_bytes": None,
            "concurrent_fragments": 1,
            "embed_metadata": True,
            "embed_thumbnail": False,
            "write_subtitles": False,
            "subtitles_langs": ["en"],
            "sponsorblock": False,
            "auto_start_po_provider": True,
            "po_provider_host": "127.0.0.1",
            "po_provider_port": 4416,
            "config_file": "configs/yt-dlp.conf",
        },
        "gallery_dl": {
            "cookies_from_browser": None,
            "fallback_browser_cookies": "firefox",
            "sleep_request": 0.0,
            "retries": 3,
            "enable_failover_to_cyberdrop": True,
            "enable_failover_to_ytdlp": True,
            "config_file": "configs/gallery-dl.json",
        },
        "telegram_dl": {
            "api_id": "",
            "api_hash": "",
            "session_name": "telegram_dl_session",
            "github_repo": "https://github.com/Alex-0099/Telegram-dl.git",
            "media_types": ["photo", "video", "document", "audio"],
            "min_file_size_mb": 0,
            "max_file_size_mb": 0,
            "organize_by_chat": True,
            "organize_by_type": True,
            "flood_sleep_threshold": 60,
            "config_file": "configs/telegram-dl.json",
        },
        "terabox_dl": {
            "github_repo": "https://github.com/Alex-0099/Terabox-DL.git",
            "ndus_cookie": "",
            "js_token": "",
            "chunk_size_mb": 4,
            "max_threads": 4,
            "auto_unpack": False,
            "config_file": "configs/terabox-dl.json",
        },
        "cyberdrop_dl": {
            "executable_path": "cyberdrop-dl",
            "config_file": "configs/cyberdrop-dl.json",
        },
        "anypic_dl": {
            "min_width": 250,
            "min_height": 250,
            "max_images_per_page": 300,
            "best_only": 0,
            "workers": 6,
            "timeout": 30,
            "retries": 3,
            "dedup": True,
            "verify_file_exists": True,
            "max_html_bytes": 5000000,
            "browser_enabled": True,
            "browser_engine": "auto",
            "browser_channel": "auto",
            "moli_url": "http://127.0.0.1:9222",
            "camoufox_geoip": False,
            "scrapling_solve_cloudflare": True,
            "browser_timeout": 45000,
            "browser_scroll_steps": 12,
            "browser_scroll_wait": 350,
            "claim_homepages": False,
            "handle_unknown_pages": True,
            "config_file": "configs/anypic-dl.json",
        },
    }

    def __init__(self, config_path: Optional[Path] = None):
        self.config_path = config_path or self.DEFAULT_CONFIG_PATH
        self.config_path = Path(self.config_path)
        self._saved_data = {}
        self._data: Dict[str, Any] = {}
        self._runtime_overrides: set[str] = set()
        self._load_env()
        self._init_example_configs()
        self.load()

    def _load_env(self) -> None:
        """Loads environment variables from project root .env if present."""
        env_file = self.PROJECT_ROOT / ".env"
        if env_file.exists():
            try:
                from dotenv import load_dotenv
                load_dotenv(env_file)
            except Exception:
                pass

    def _init_example_configs(self) -> None:
        """Copies configs/*.example.json to configs/*.json on fresh installs if missing."""
        configs_dir = self.PROJECT_ROOT / "configs"
        if not configs_dir.exists():
            return
        for example_file in configs_dir.glob("*.example.json"):
            target_name = example_file.name.replace(".example.json", ".json")
            target_path = configs_dir / target_name
            if not target_path.exists():
                try:
                    shutil.copy2(example_file, target_path)
                except Exception:
                    pass

    def load(self) -> None:
        """
        Load configuration from JSON file or initialize with defaults.
        Performs deep-merge migration so existing user configurations
        receive new schema keys automatically without losing customizations.
        """
        if not self.config_path.exists():
            self._data = copy.deepcopy(self.DEFAULT_SCHEMA)
            self.save()
            return

        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if not isinstance(loaded, dict):
                    raise ConfigError('Configuration must be a JSON object')
                self._data = loaded
        except json.JSONDecodeError as e:
            raise ConfigError(f"Invalid JSON in config file: {e}")

        # Deep-merge defaults for any missing keys
        schema_defaults = copy.deepcopy(self.DEFAULT_SCHEMA)
        modified = _deep_merge(self._data, schema_defaults)
        self.validate(self._data)
        modified = modified or any(self._data.get(section, {}).get(key) not in ('', None)
                                   for section, key in (path.split('.') for path in self.SECRET_PATHS))
        secrets_path = self.config_path.with_suffix('.secrets.json')
        if secrets_path.exists():
            try:
                secrets = json.loads(secrets_path.read_text(encoding='utf-8'))
                if not isinstance(secrets, dict):
                    raise ValueError('Private configuration must be an object')
                for path in self.SECRET_PATHS:
                    section, key = path.split('.')
                    if path in secrets:
                        self._data[section][key] = secrets[path]
            except (OSError, ValueError, TypeError) as exc:
                raise ConfigError('Cannot read private configuration; original file preserved') from exc
        self.validate(self._data)
        self._saved_data = copy.deepcopy(self._data)

        # Update version if schema is newer
        if self._data.get("version") != self.DEFAULT_SCHEMA["version"]:
            self._data["version"] = self.DEFAULT_SCHEMA["version"]
            modified = True

        if modified:
            self.save()

    def save(self) -> None:
        """Persist current configuration to disk (runtime overrides excluded)."""
        try:
            # Runtime-only overrides must never reach disk. Build the persist
            # view with each overridden key restored to its last-saved value.
            persist_data = self._persist_view(self._data, self._runtime_overrides)
            # Validate what will actually be written, not a transient override.
            self.validate(persist_data)
            with file_lock(self.config_path):
                public = {}
                private_path = self.config_path.with_suffix('.secrets.json')
                private = {}
                if self.config_path.exists():
                    public = json.loads(self.config_path.read_text(encoding='utf-8'))
                if private_path.exists():
                    private = json.loads(private_path.read_text(encoding='utf-8'))
                previous = getattr(self, '_saved_data', {})
                for section, value in persist_data.items():
                    if not isinstance(value, dict):
                        if section not in previous or previous[section] != value:
                            public[section] = value
                        continue
                    public.setdefault(section, {})
                    for key, val in value.items():
                        path = f'{section}.{key}'
                        changed = key not in previous.get(section, {}) or previous[section][key] != val
                        if path in self.SECRET_PATHS:
                            if changed or path not in private:
                                private[path] = val
                            public[section][key] = self.DEFAULT_SCHEMA[section][key]
                        elif changed or key not in public[section]:
                            public[section][key] = val
                # Persist private values first, then remove any legacy public secrets.
                if private:
                    atomic_json_write(private_path, private)
                atomic_json_write(self.config_path, public)
                self._saved_data = copy.deepcopy(persist_data)
        except OSError as e:
            raise ConfigError(f"Failed to write config file: {e}")

    def reset_defaults(self) -> None:
        """Resets configuration back to pristine factory defaults."""
        self._data = copy.deepcopy(self.DEFAULT_SCHEMA)
        self._runtime_overrides.clear()
        self.save()
        self._init_example_configs()

    def get(self, section: str, key: Optional[str] = None, default: Any = None) -> Any:
        """Retrieve a specific section or key."""
        if section in self._data and not isinstance(self._data[section], dict):
            return self._data[section]
        sec_data = self._data.get(section, {})
        if not isinstance(sec_data, dict):
            return default if key is not None else sec_data
        if key is None:
            return sec_data
        return sec_data.get(key, default)

    def set_runtime(self, section: str, key: str, value: Any) -> None:
        """Set an in-memory override for this process; save() never persists it.

        Section/key spelling is normalized (hyphen/underscore/flat aliases), so a
        later real write through ``set_path`` clears the same override.
        """
        resolved = self.resolve_key_path(f"{section}.{key}") or f"{section}.{key}"
        norm_section, _, norm_key = resolved.partition('.')
        norm_section = norm_section.replace('-', '_')
        if not norm_key:
            raise ConfigError(f"Invalid setting path: {section}.{key}")
        current = self._data.get(norm_section)
        if not isinstance(current, dict):
            current = {}
            self._data[norm_section] = current
        current[norm_key] = value
        self._runtime_overrides.add(f"{norm_section}.{norm_key}")

    def set(self, section: str, key: str, value: Any) -> None:
        """Set a configuration option in memory and persist it."""
        self.update_many({f"{section}.{key}": value})

    def _persist_view(self, data: dict, overrides: Set[str]) -> dict:
        """Return *data* with runtime-only overrides restored to their saved values."""
        view = copy.deepcopy(data)
        for path in overrides:
            section, _, key = path.partition('.')
            section_data = view.get(section)
            if not isinstance(section_data, dict):
                continue
            saved_section = self._saved_data.get(section, {})
            if isinstance(saved_section, dict) and key in saved_section:
                section_data[key] = saved_section[key]
            else:
                section_data.pop(key, None)
        return view

    def update_many(self, updates: Dict[str, Any]) -> None:
        """Validate and persist several dotted-path settings as one transaction.

        Either every value is applied and written once, or nothing changes.
        Used by the GUI settings form so a bad later value cannot leave a
        half-applied configuration on disk.
        """
        candidate = copy.deepcopy(self._data)
        for path, value in updates.items():
            section, _, key = path.partition('.')
            if not section or not key:
                raise ConfigError(f"Invalid setting path: {path}")
            current = candidate.get(section)
            if not isinstance(current, dict):
                current = {}
                candidate[section] = current
            current[key] = value
        # Validate what will be persisted; transient runtime overrides on keys
        # not part of this update must not block it.
        validation_overrides = set(self._runtime_overrides) - set(updates)
        self.validate(self._persist_view(candidate, validation_overrides))
        snapshots = self._snapshot_config_files()
        previous = self._data
        previous_overrides = set(self._runtime_overrides)
        # A real update supersedes a runtime override for that key.
        for path in updates:
            self._runtime_overrides.discard(path)
        self._data = candidate
        try:
            self.save()
        except BaseException:
            self._data = previous
            self._runtime_overrides = previous_overrides
            self._restore_config_files(snapshots)
            raise

    def _snapshot_config_files(self) -> Dict[Path, Optional[str]]:
        """Capture public + secrets files so a failed save can be rolled back."""
        private_path = self.config_path.with_suffix('.secrets.json')
        snapshots: Dict[Path, Optional[str]] = {}
        for path in (self.config_path, private_path):
            try:
                snapshots[path] = path.read_text(encoding='utf-8')
            except OSError:
                snapshots[path] = None
        return snapshots

    def _restore_config_files(self, snapshots: Dict[Path, Optional[str]]) -> None:
        for path, payload in snapshots.items():
            try:
                if payload is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_text_write(path, payload)
            except OSError:
                logger.exception("Could not roll back configuration file %s", path)

    FLAT_KEY_ALIASES: Dict[str, str] = {
        "max_per_domain": "domain_limits.max_per_domain",
        "max-per-domain": "domain_limits.max_per_domain",
        "domain_guard": "domain_limits.enabled",
        "domain-guard": "domain_limits.enabled",
        "concurrent_downloads": "general.concurrent_downloads",
        "concurrent-downloads": "general.concurrent_downloads",
        "download_dir": "general.download_dir",
        "download-dir": "general.download_dir",
        "proxy": "network.proxy",
        "rate_limit": "network.rate_limit",
        "rate-limit": "network.rate_limit",
        "timeout": "network.timeout",
        "user_agent": "network.user_agent",
        "user-agent": "network.user_agent",
        "notifications": "general.notifications",
        "play_sound": "general.play_sound",
        "play-sound": "general.play_sound",
        "retry_failed_attempts": "general.retry_failed_attempts",
        "retry-failed-attempts": "general.retry_failed_attempts",
        "organize_by_backend": "general.organize_by_backend",
        "organize-by-backend": "general.organize_by_backend",
        "organize_by_site": "general.organize_by_site",
        "organize-by-site": "general.organize_by_site",
        "auto_detect_backend": "general.auto_detect_backend",
        "auto-detect-backend": "general.auto_detect_backend",
        "default_interface": "general.default_interface",
        "default-interface": "general.default_interface",
        **{name: f"engine_limits.{name}" for name in settings.ENGINE_LIMITS},
        **{alias: f"engine_limits.{canonical}" for alias, canonical in settings.ENGINE_ALIASES.items()},
        "archive_enabled": "archive.enabled",
        "archive-enabled": "archive.enabled",
        "db_path": "archive.db_path",
        "db-path": "archive.db_path",
        "dedup_by_url": "archive.dedup_by_url",
        "dedup-by-url": "archive.dedup_by_url",
        "dedup_by_hash": "archive.dedup_by_hash",
        "dedup-by-hash": "archive.dedup_by_hash",
        "verify_file_exists": "archive.verify_file_exists",
        "verify-file-exists": "archive.verify_file_exists",
    }

    def resolve_key_path(self, key_or_path: str) -> Optional[str]:
        """
        Resolves a user-provided setting key (either flat alias or dot-path)
        to its canonical dot-notation path in the configuration schema.
        Returns None if key cannot be resolved.
        """
        cleaned = key_or_path.strip()
        if not cleaned:
            return None

        # 1. Direct alias match
        norm_key = cleaned.lower()
        if norm_key in self.FLAT_KEY_ALIASES:
            return self.FLAT_KEY_ALIASES[norm_key]
        alt_norm = norm_key.replace("-", "_")
        if alt_norm in self.FLAT_KEY_ALIASES:
            return self.FLAT_KEY_ALIASES[alt_norm]

        # 2. Dot-notation path normalization
        if "." in cleaned:
            parts = cleaned.split(".", 1)
            sec, key = parts[0], parts[1]
            sec_norm = sec.lower().replace("-", "_")
            sec_hyphen = sec.lower().replace("_", "-")

            matched_sec = None
            for s in self.DEFAULT_SCHEMA.keys():
                if s.lower() in (sec_norm, sec_hyphen):
                    matched_sec = s
                    break

            if matched_sec:
                sec_dict = self.DEFAULT_SCHEMA.get(matched_sec, {})
                if isinstance(sec_dict, dict):
                    k_norm = key.lower().replace("-", "_")
                    k_hyphen = key.lower().replace("_", "-")
                    for k in sec_dict.keys():
                        if k.lower() in (k_norm, k_hyphen, key.lower()):
                            return f"{matched_sec}.{k}"
                return f"{matched_sec}.{key}"
            return cleaned

        # 3. Dynamic search across known sections for flat key
        target_norm = cleaned.lower().replace("-", "_")
        if cleaned in self._data and not isinstance(self._data[cleaned], dict):
            return cleaned

        matches = []
        for sec_name, sec_val in self.DEFAULT_SCHEMA.items():
            if isinstance(sec_val, dict):
                for k in sec_val.keys():
                    if k.lower() == cleaned.lower() or k.lower().replace("-", "_") == target_norm:
                        matches.append(f"{sec_name}.{k}")

        if len(matches) >= 1:
            return matches[0]

        return None

    ENV_CREDENTIAL_MAP: Dict[str, str] = dict(settings.ENV_CREDENTIAL_MAP)

    def get_path(self, path: str, default: Any = None) -> Any:
        """
        Retrieves a setting using dot-notation or flat key alias.
        Automatically normalizes between hyphens and underscores for engine and section names.
        Falls back to environment variables for sensitive credentials if unset.
        """
        sec_under = path.replace("-", "_")
        sec_hyphen = path.replace("_", "-")
        if sec_under in self._data and isinstance(self._data[sec_under], dict):
            return self._data[sec_under]
        if sec_hyphen in self._data and isinstance(self._data[sec_hyphen], dict):
            return self._data[sec_hyphen]

        resolved = self.resolve_key_path(path) or path

        parts = resolved.split(".")
        current = self._data
        for part in parts:
            if not isinstance(current, dict):
                current = default
                break
            if part in current:
                current = current[part]
            elif part.replace("-", "_") in current:
                current = current[part.replace("-", "_")]
            elif part.replace("_", "-") in current:
                current = current[part.replace("_", "-")]
            else:
                current = default
                break

        # Fallback to environment variable if setting is unset/empty
        if current is None or current == "":
            env_val = settings.env_value_for(resolved)
            if env_val:
                return env_val

        return current

    def set_path(self, path: str, value: Any) -> str:
        """
        Sets a setting using dot-notation or flat key alias, applying type coercion,
        and persists to disk. Returns the canonical resolved path that was set.
        Raises ConfigError if the key cannot be resolved or is invalid.
        """
        resolved = self.resolve_key_path(path)
        if not resolved:
            if "." in path:
                resolved = path
            else:
                raise ConfigError(
                    f"Unknown configuration key '{path}'. "
                    f"Type 'config' to see available settings or use dot notation (e.g. 'domain_limits.max_per_domain')."
                )

        coerced = coerce_value(value)
        parts = resolved.split(".")
        known = self._data
        for part in parts:
            if not isinstance(known, dict) or part not in known:
                raise ConfigError(f'Unknown configuration key: {resolved}')
            known = known[part]
        current = self._data
        for part in parts[:-1]:
            norm_part = part
            if norm_part not in current:
                if norm_part.replace("-", "_") in current:
                    norm_part = norm_part.replace("-", "_")
                elif norm_part.replace("_", "-") in current:
                    norm_part = norm_part.replace("_", "-")
                else:
                    current[norm_part] = {}
            current = current[norm_part]

        last_part = parts[-1]
        if last_part not in current:
            if last_part.replace("-", "_") in current:
                last_part = last_part.replace("-", "_")
            elif last_part.replace("_", "-") in current:
                last_part = last_part.replace("_", "-")
        old_data = copy.deepcopy(self._data)
        old_overrides = set(self._runtime_overrides)
        snapshots = self._snapshot_config_files()
        current[last_part] = coerced
        # A real write supersedes any runtime override for this key.
        override_path = ".".join(parts[:-1] + [last_part])
        self._runtime_overrides.discard(override_path)
        self._runtime_overrides.discard(resolved)
        try:
            self.save()
        except BaseException:
            self._data = old_data
            self._runtime_overrides = old_overrides
            self._restore_config_files(snapshots)
            raise
        return resolved

    @property
    def download_dir(self) -> Path:
        """Get the base download directory as a resolved Path."""
        raw_dir = self.get("general", "download_dir", "downloads")
        p = Path(raw_dir)
        if not p.is_absolute():
            return (self.PROJECT_ROOT / p).resolve()
        return p.resolve()

    @property
    def default_interface(self) -> str:
        """Return the no-argument interface: ``cli`` or ``tui``."""
        value = str(self.get("general", "default_interface", "cli")).strip().lower()
        return value if value in ("cli", "tui") else "cli"

    @property
    def archive_db_path(self) -> Path:
        """Get the SQLite archive database path as a resolved Path."""
        raw_path = self.get("archive", "db_path", "data/archive.db")
        p = Path(raw_path)
        if not p.is_absolute():
            return (self.PROJECT_ROOT / p).resolve()
        return p.resolve()

    @property
    def archive_enabled(self) -> bool:
        """Checks if the SQLite deduplication archive is enabled."""
        return bool(self.get("archive", "enabled", True))

    @property
    def notifications_enabled(self) -> bool:
        """Checks if audio chimes / notification alerts are enabled."""
        gen = self.get("general") or {}
        if gen.get("notifications") is False or gen.get("play_sound") is False:
            return False
        if "notifications" in gen:
            return bool(gen["notifications"])
        if "play_sound" in gen:
            return bool(gen["play_sound"])
        return True

    @property
    def proxy(self) -> Optional[str]:
        """Returns the global network proxy if set."""
        return self.get_path('network.proxy') or None

    @property
    def engine_limits(self) -> Dict[str, int]:
        """Returns the dictionary of per-engine concurrency constraints."""
        limits = self.get("engine_limits") or {}
        if not isinstance(limits, dict):
            return dict(self.DEFAULT_SCHEMA["engine_limits"])
        return dict(limits)

    def get_engine_limit(self, engine_name: str, default: int = 999) -> int:
        """Returns max allowed concurrent jobs for an engine (hyphen/underscore safe)."""
        limits = self.engine_limits
        candidate = settings.canonical_engine(engine_name)
        if candidate in limits:
            return limits[candidate]
        # Custom user keys may use either spelling; preserve the historical lookup.
        for alternate in (candidate.replace("-", "_"), candidate.replace("_", "-")):
            if alternate in limits:
                return limits[alternate]
        return default

    @property
    def domain_limits(self) -> Dict[str, Any]:
        """Returns domain-level connection rate limiting settings."""
        dl = self.get("domain_limits") or {}
        if not isinstance(dl, dict):
            return dict(self.DEFAULT_SCHEMA["domain_limits"])
        return dict(dl)

    def get_max_per_domain(self) -> int:
        """Returns the maximum allowed simultaneous connections to a single hostname."""
        dl = self.domain_limits
        if not dl.get("enabled", True):
            return 999
        return int(dl.get("max_per_domain", 1))

    def get_backend_config(self, backend_name: str) -> Dict[str, Any]:
        """Returns isolated dictionary settings for a specific backend, incorporating environment credentials."""
        # Normalize name (yt-dlp -> yt_dlp)
        clean_name = settings.canonical_engine(backend_name).replace("-", "_")
        sec = self._data.get(clean_name, {})
        if not isinstance(sec, dict):
            sec = {}
        res = dict(sec)

        # Inject environment variable credentials if not configured in JSON.
        # Backend sections share the canonical path registry with get_path().
        for path in settings.ENV_CREDENTIAL_MAP:
            path_section, _, path_key = path.partition('.')
            if path_section != clean_name or res.get(path_key):
                continue
            env_val = settings.env_value_for(path)
            if env_val:
                res[path_key] = env_val

        # Inject global proxy fallback into backend config if not overridden
        if self.proxy and not res.get("proxy"):
            res["proxy"] = self.proxy
        net = self.get('network') or {}
        for key in ('timeout', 'user_agent'):
            if net.get(key) is not None:
                res.setdefault(key, net[key])
        if net.get('rate_limit') is not None:
            res.setdefault('rate_limit_bytes', net['rate_limit'])
        return res

    SECRET_PATHS = tuple(settings.ENV_CREDENTIAL_MAP)

    @classmethod
    def validate(cls, data):
        for section, defaults in cls.DEFAULT_SCHEMA.items():
            if isinstance(defaults, dict) and not isinstance(data.get(section), dict):
                raise ConfigError(f'{section} must be an object')
            if not isinstance(defaults, dict):
                continue
            for key, default in defaults.items():
                value = data[section].get(key, default)
                path = f'{section}.{key}'
                if isinstance(default, bool) and not isinstance(value, bool):
                    raise ConfigError(f'{path} must be true or false')
                if isinstance(default, int) and not isinstance(default, bool):
                    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                        raise ConfigError(f'{path} must be a nonnegative integer')
                if section == 'engine_limits' or path in ('general.concurrent_downloads', 'domain_limits.max_per_domain', 'network.timeout'):
                    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
                        raise ConfigError(f'{path} must be positive')
                if isinstance(default, list) and not isinstance(value, list):
                    raise ConfigError(f'{path} must be a list')
                if isinstance(default, str) and path != 'telegram_dl.api_id' and value is not None and not isinstance(value, str):
                    raise ConfigError(f'{path} must be text')
                if path == 'general.default_interface' and value not in ('cli', 'tui'):
                    raise ConfigError("general.default_interface must be 'cli' or 'tui'")
                if key in ('download_dir', 'db_path') and (not isinstance(value, str) or not value.strip()):
                    raise ConfigError(f'{path} must be a nonempty path')
                if isinstance(value, float) and not math.isfinite(value):
                    raise ConfigError(f'{path} must be finite')
        for section in ('engine_limits',):
            for key, value in data.get(section, {}).items():
                if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                    raise ConfigError(f'{section}.{key} must be a positive integer')
        api_id = data['telegram_dl'].get('api_id')
        if api_id not in ('', None) and (isinstance(api_id, bool) or not str(api_id).isdigit() or int(api_id) <= 0):
            raise ConfigError('telegram_dl.api_id must be a positive Telegram API ID')
        for path in ('network.rate_limit', 'yt_dlp.rate_limit_bytes'):
            section, key = path.split('.')
            value = data[section].get(key)
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0):
                raise ConfigError(f'{path} must be a positive number or null')
        for key in ('proxy', 'user_agent'):
            value = data['network'].get(key)
            if value is not None and not isinstance(value, str):
                raise ConfigError(f'network.{key} must be text or null')
