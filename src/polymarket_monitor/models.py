"""Core data models for markets, orderbooks, alerts, and latency telemetry."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import statistics


class AlertType(str, Enum):
    SPREAD = "SPREAD"
    LIQUIDITY = "LIQUIDITY"
    PROB_MOVE = "PROB_MOVE"


@dataclass(frozen=True)
class TokenMeta:
    """Metadata for one outcome token (YES or NO) of a Polymarket market."""

    token_id: str
    market_name: str
    side: str  # "YES" or "NO"
    market_slug: str = ""
    volume_24h: float = 0.0


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Point-in-time metrics derived from the real in-memory L2 orderbook."""

    token_id: str
    best_bid: float | None
    best_ask: float | None
    spread_cents: float | None
    mid_price: float | None
    bid_depth_usd: float
    ask_depth_usd: float
    total_depth_usd: float
    band_cents: float
    bid_levels: int
    ask_levels: int
    timestamp: float  # Unix epoch seconds (local wall time of the last book update)


@dataclass
class BinanceTicker:
    """Latest BTCUSDT trade price and short-term rolling % change."""

    symbol: str = "BTCUSDT"
    price: float | None = None
    last_event_ms: int | None = None
    last_local_ts: float | None = None
    endpoint: str = ""
    _history: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=4000))

    def record(self, price: float, local_ts: float, event_ms: int | None = None, window_sec: float = 60.0) -> None:
        self.price = price
        self.last_local_ts = local_ts
        self.last_event_ms = event_ms
        self._history.append((local_ts, price))
        cutoff = local_ts - window_sec
        while len(self._history) > 1 and self._history[0][0] < cutoff:
            self._history.popleft()

    @property
    def change_pct(self) -> float | None:
        if self.price is None or not self._history:
            return None
        base_price = self._history[0][1]
        if base_price <= 0:
            return None
        return ((self.price - base_price) / base_price) * 100.0


@dataclass
class LatencyStats:
    """Rolling telemetry for wire latency (local_recv - exchange_ts) and local processing time."""

    wire_ms: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    proc_ms: deque[float] = field(default_factory=lambda: deque(maxlen=500))
    total_events: int = 0

    def record(self, wire_ms: float | None, proc_ms: float) -> None:
        self.total_events += 1
        if wire_ms is not None:
            self.wire_ms.append(wire_ms)
        self.proc_ms.append(proc_ms)

    def summary(self) -> dict[str, float | int | None]:
        def _stats(buf: deque[float]) -> tuple[float | None, float | None]:
            if not buf:
                return None, None
            ordered = sorted(buf)
            med = statistics.median(ordered)
            p90 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
            return round(med, 2), round(p90, 2)

        wire_med, wire_p90 = _stats(self.wire_ms)
        proc_med, proc_p90 = _stats(self.proc_ms)
        return {
            "events": self.total_events,
            "wire_median_ms": wire_med,
            "wire_p90_ms": wire_p90,
            "proc_median_ms": proc_med,
            "proc_p90_ms": proc_p90,
        }


@dataclass(frozen=True)
class AlertEvent:
    """Structured alert ready for Telegram or dry-run stdout."""

    alert_type: AlertType
    market_name: str
    token_id: str
    side: str
    best_bid: float | None
    best_ask: float | None
    spread_cents: float | None
    depth_before_usd: float
    depth_after_usd: float
    depth_band_cents: float
    bid_depth_before_usd: float
    bid_depth_after_usd: float
    ask_depth_before_usd: float
    ask_depth_after_usd: float
    btc_price: float | None
    btc_change_pct: float | None
    wire_latency_ms: float | None
    proc_latency_ms: float
    detail: str
    t_recv: float = 0.0  # epoch seconds, WS frame received
    t_proc_done: float = 0.0  # epoch seconds, alert evaluation finished
    triggered_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
