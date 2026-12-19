"""Configuration and live-adjustable alert thresholds."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class AlertThresholds:
    """Mutable alert thresholds adjustable at runtime via Telegram /settings."""

    spread_cents: float = 3.0
    depth_band_cents: float = 2.0
    depth_drop_pct: float = 40.0
    depth_min_baseline_usd: float = 100.0
    depth_baseline_window_sec: float = 120.0
    prob_move_cents: float = 5.0
    prob_window_sec: float = 60.0
    cooldown_sec: float = 120.0
    allow_tail_markets: bool = False
    tail_min_mid: float = 0.05
    tail_max_mid: float = 0.95

    def update_setting(self, key: str, value: float) -> tuple[bool, str]:
        """Validate and update a single runtime threshold."""
        validators: dict[str, tuple[float, float, str]] = {
            "spread_cents": (0.1, 50.0, "Spread threshold (cents)"),
            "depth_drop_pct": (5.0, 99.0, "Depth drop threshold (%)"),
            "prob_move_cents": (0.5, 50.0, "Probability movement threshold (cents)"),
            "cooldown_sec": (5.0, 3600.0, "Alert cooldown (seconds)"),
            "depth_band_cents": (0.5, 20.0, "Depth band (±cents)"),
            "depth_min_baseline_usd": (10.0, 1_000_000.0, "Min depth baseline (USD)"),
            "prob_window_sec": (5.0, 3600.0, "Probability rolling window (seconds)"),
        }
        if key not in validators:
            allowed = ", ".join(sorted(validators))
            return False, f"Unknown setting '{key}'. Allowed: {allowed}"
        lo, hi, label = validators[key]
        if not (lo <= value <= hi):
            return False, f"{label} must be between {lo} and {hi} (got {value})."
        setattr(self, key, float(value))
        return True, f"Updated {key} = {getattr(self, key):g}"


@dataclass
class MonitorConfig:
    """Top-level configuration for the read-only monitor."""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    token_ids: list[str] = field(default_factory=list)
    market_name: str = ""
    market_query: str = "bitcoin"
    dry_run: bool = False
    persist_settings: bool = True
    duration_sec: float | None = None
    thresholds: AlertThresholds = field(default_factory=AlertThresholds)

    # Public read-only endpoints (no auth, no trading keys)
    gamma_api_base: str = "https://gamma-api.polymarket.com"
    polymarket_clob_ws: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    binance_ws_urls: tuple[str, ...] = (
        "wss://data-stream.binance.vision/ws/btcusdt@trade",
        "wss://stream.binance.com:443/ws/btcusdt@trade",
    )

    @classmethod
    def from_env(cls) -> "MonitorConfig":
        raw_tokens = os.getenv("POLYMARKET_TOKEN_IDS", "").strip()
        token_ids = [t.strip() for t in raw_tokens.split(",") if t.strip()]
        thresholds = AlertThresholds(
            spread_cents=_env_float("SPREAD_ALERT_CENTS", 3.0),
            depth_band_cents=_env_float("DEPTH_BAND_CENTS", 2.0),
            depth_drop_pct=_env_float("DEPTH_DROP_PCT", 40.0),
            depth_min_baseline_usd=_env_float("DEPTH_MIN_BASELINE_USD", 100.0),
            prob_move_cents=_env_float("PROB_MOVE_CENTS", 5.0),
            prob_window_sec=_env_float("PROB_WINDOW_SEC", 60.0),
            cooldown_sec=_env_float("ALERT_COOLDOWN_SEC", 120.0),
            allow_tail_markets=_env_bool("ALLOW_TAIL_MARKETS", False),
            tail_min_mid=_env_float("TAIL_MIN_MID", 0.05),
            tail_max_mid=_env_float("TAIL_MAX_MID", 0.95),
        )
        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            token_ids=token_ids,
            market_name=os.getenv("POLYMARKET_MARKET_NAME", "").strip(),
            market_query=os.getenv("POLYMARKET_MARKET_QUERY", "bitcoin").strip() or "bitcoin",
            thresholds=thresholds,
        )
