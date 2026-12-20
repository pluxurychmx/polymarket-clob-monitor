"""Persist /settings thresholds and Telegram subscribers in a gitignored local JSON file."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .config import AlertThresholds

logger = logging.getLogger(__name__)

PERSIST_KEYS = (
    "spread_cents",
    "depth_band_cents",
    "depth_drop_pct",
    "depth_min_baseline_usd",
    "prob_move_cents",
    "prob_window_sec",
    "cooldown_sec",
    "allow_tail_markets",
    "tail_min_mid",
    "tail_max_mid",
)

SUBSCRIBERS_KEY = "subscribers"
SEEN_KEY = "seen_users"

DEFAULT_PATH = Path(".runtime_settings.json")


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return {}


def _write(path: Path, data: dict) -> None:
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("Could not save %s: %s", path, exc)


def load_settings(thresholds: AlertThresholds, path: Path = DEFAULT_PATH) -> bool:
    """Mutate thresholds in-place from a previously saved JSON file (if present)."""
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not load settings from %s: %s", path, exc)
        return False
    if not isinstance(data, dict):
        return False
    for key in PERSIST_KEYS:
        if key not in data:
            continue
        try:
            setattr(thresholds, key, type(getattr(thresholds, key))(data[key]))
        except (TypeError, ValueError) as exc:
            logger.warning("Skipping invalid setting %s=%r (%s)", key, data[key], exc)
    logger.info("Loaded runtime settings from %s", path)
    return True


def save_settings(thresholds: AlertThresholds, path: Path = DEFAULT_PATH) -> None:
    """Write current thresholds, preserving subscriber lists stored in the same file."""
    payload = _read(path)
    payload.update({k: getattr(thresholds, k) for k in PERSIST_KEYS})
    _write(path, payload)


def _id_list(data: dict, key: str) -> list[str]:
    raw = data.get(key, [])
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if isinstance(x, (str, int)) and str(x)]


def load_subscribers(path: Path = DEFAULT_PATH) -> tuple[set[str], set[str]]:
    """Return (active subscriber chat_ids, all chat_ids ever seen via /start)."""
    data = _read(path)
    return set(_id_list(data, SUBSCRIBERS_KEY)), set(_id_list(data, SEEN_KEY))


def save_subscribers(subscribers: set[str], seen: set[str], path: Path = DEFAULT_PATH) -> None:
    """Persist subscriber sets, preserving thresholds stored in the same file."""
    payload = _read(path)
    payload[SUBSCRIBERS_KEY] = sorted(subscribers)
    payload[SEEN_KEY] = sorted(seen | subscribers)
    _write(path, payload)
