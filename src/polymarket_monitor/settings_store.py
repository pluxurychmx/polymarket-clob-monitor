"""Persist /settings thresholds to a gitignored local JSON file."""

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

DEFAULT_PATH = Path(".runtime_settings.json")


def load_settings(thresholds: AlertThresholds, path: Path = DEFAULT_PATH) -> bool:
    """Mutate thresholds in-place from a previously saved JSON file (if present)."""
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not load settings from %s: %s", path, exc)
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
    """Write current thresholds to a gitignored local JSON file."""
    payload = {k: getattr(thresholds, k) for k in PERSIST_KEYS}
    try:
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not save settings to %s: %s", path, exc)
