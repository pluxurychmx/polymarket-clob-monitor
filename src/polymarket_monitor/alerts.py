"""Microstructure alert engine with cooldown, deduplication, and tail-price guard."""

from __future__ import annotations

import statistics
import time
from collections import deque
from datetime import datetime, timezone

from .config import AlertThresholds
from .models import AlertEvent, AlertType, BinanceTicker, OrderBookSnapshot, TokenMeta


def _median(hist: deque[tuple[float, float, float]], idx: int, default: float) -> float:
    return statistics.median(h[idx] for h in hist) if hist else default


class AlertEngine:
    """Evaluates Spread, Liquidity (observed ±band bid/ask depth), and Probability Movement alerts."""

    def __init__(self, thresholds: AlertThresholds) -> None:
        self.thresholds = thresholds
        # token -> deque[(ts, bid_depth_usd, ask_depth_usd)]
        self._depth_history: dict[str, deque[tuple[float, float, float]]] = {}
        self._mid_history: dict[str, deque[tuple[float, float]]] = {}
        self._last_alert_ts: dict[tuple[str, AlertType], float] = {}

    def reset_token(self, token_id: str) -> None:
        """Drop rolling history for a token (e.g. after a market rollover)."""
        self._depth_history.pop(token_id, None)
        self._mid_history.pop(token_id, None)

    def _try_fire(self, token_id: str, alert_type: AlertType, now: float) -> bool:
        key = (token_id, alert_type)
        last = self._last_alert_ts.get(key)
        if last is not None and (now - last) < self.thresholds.cooldown_sec:
            return False
        self._last_alert_ts[key] = now
        return True

    def evaluate(
        self,
        meta: TokenMeta,
        snap: OrderBookSnapshot,
        btc: BinanceTicker,
        wire_latency_ms: float | None = None,
        proc_latency_ms: float = 0.0,
        t_recv: float | None = None,
    ) -> list[AlertEvent]:
        th = self.thresholds
        now = snap.timestamp
        alerts: list[AlertEvent] = []

        hist = self._depth_history.setdefault(meta.token_id, deque(maxlen=2000))
        while hist and hist[0][0] < now - th.depth_baseline_window_sec:
            hist.popleft()
        bid_base = _median(hist, 1, snap.bid_depth_usd)
        ask_base = _median(hist, 2, snap.ask_depth_usd)

        def make(alert_type: AlertType, detail: str) -> AlertEvent:
            return AlertEvent(
                alert_type=alert_type,
                market_name=meta.market_name,
                token_id=meta.token_id,
                side=meta.side,
                best_bid=snap.best_bid,
                best_ask=snap.best_ask,
                spread_cents=snap.spread_cents,
                depth_before_usd=round(bid_base + ask_base, 2),
                depth_after_usd=snap.total_depth_usd,
                depth_band_cents=snap.band_cents,
                bid_depth_before_usd=round(bid_base, 2),
                bid_depth_after_usd=snap.bid_depth_usd,
                ask_depth_before_usd=round(ask_base, 2),
                ask_depth_after_usd=snap.ask_depth_usd,
                btc_price=btc.price,
                btc_change_pct=btc.change_pct,
                wire_latency_ms=wire_latency_ms,
                proc_latency_ms=proc_latency_ms,
                detail=detail,
                t_recv=t_recv if t_recv is not None else now,
                t_proc_done=time.time(),
                triggered_at=datetime.fromtimestamp(now, tz=timezone.utc),
            )

        # 1. Spread (absolute cents + tail-price guard)
        if snap.spread_cents is not None and snap.mid_price is not None:
            in_tail = snap.mid_price < th.tail_min_mid or snap.mid_price > th.tail_max_mid
            if (not in_tail or th.allow_tail_markets) and snap.spread_cents >= th.spread_cents:
                if self._try_fire(meta.token_id, AlertType.SPREAD, now):
                    alerts.append(make(
                        AlertType.SPREAD,
                        f"Spread widened to {snap.spread_cents:.2f}¢ "
                        f"(threshold {th.spread_cents:.2f}¢, mid {snap.mid_price:.3f})",
                    ))

        # 2. Liquidity: observed ±band depth, BID and ASK sides evaluated separately
        if hist and snap.best_bid is not None and snap.best_ask is not None:
            drops = []
            for label, base, cur in (("BID", bid_base, snap.bid_depth_usd), ("ASK", ask_base, snap.ask_depth_usd)):
                if base >= th.depth_min_baseline_usd:
                    pct = (base - cur) / base * 100.0
                    if pct >= th.depth_drop_pct:
                        drops.append(f"{label} -{pct:.1f}%")
            if drops and self._try_fire(meta.token_id, AlertType.LIQUIDITY, now):
                alerts.append(make(
                    AlertType.LIQUIDITY,
                    f"Observed ±{snap.band_cents:g}¢ depth dropped: {', '.join(drops)} "
                    f"(threshold {th.depth_drop_pct:g}%)",
                ))
        hist.append((now, snap.bid_depth_usd, snap.ask_depth_usd))

        # 3. Probability movement over rolling mid window
        if snap.mid_price is not None:
            mids = self._mid_history.setdefault(meta.token_id, deque(maxlen=4000))
            while mids and mids[0][0] < now - th.prob_window_sec:
                mids.popleft()
            if mids:
                ref = max((m for _, m in mids), key=lambda m: abs(snap.mid_price - m))
                delta = (snap.mid_price - ref) * 100.0
                if abs(delta) >= th.prob_move_cents and self._try_fire(meta.token_id, AlertType.PROB_MOVE, now):
                    sign = "+" if delta > 0 else ""
                    alerts.append(make(
                        AlertType.PROB_MOVE,
                        f"Mid moved {sign}{delta:.2f}¢ in ≤{int(th.prob_window_sec)}s "
                        f"({ref:.3f} → {snap.mid_price:.3f}, threshold {th.prob_move_cents:g}¢)",
                    ))
            mids.append((now, snap.mid_price))

        return alerts
