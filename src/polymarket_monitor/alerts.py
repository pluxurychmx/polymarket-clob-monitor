"""Microstructure alert engine with cooldown, deduplication, and tail-price guard."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import statistics

from .config import AlertThresholds
from .models import AlertEvent, AlertType, BinanceTicker, OrderBookSnapshot, TokenMeta


class AlertEngine:
    """Evaluates Spread, Liquidity (±2¢ USD depth), and Probability Movement alerts."""

    def __init__(self, thresholds: AlertThresholds) -> None:
        self.thresholds = thresholds
        self._depth_history: dict[str, deque[tuple[float, float]]] = {}
        self._mid_history: dict[str, deque[tuple[float, float]]] = {}
        self._last_alert_ts: dict[tuple[str, AlertType], float] = {}

    def _can_fire(self, token_id: str, alert_type: AlertType, now: float) -> bool:
        key = (token_id, alert_type)
        last = self._last_alert_ts.get(key)
        if last is None:
            return True
        return (now - last) >= self.thresholds.cooldown_sec

    def _mark_fired(self, token_id: str, alert_type: AlertType, now: float) -> None:
        self._last_alert_ts[(token_id, alert_type)] = now

    def evaluate(
        self,
        meta: TokenMeta,
        snap: OrderBookSnapshot,
        btc: BinanceTicker,
        wire_latency_ms: float | None = None,
        proc_latency_ms: float = 0.0,
    ) -> list[AlertEvent]:
        """Evaluate all three microstructure alerts for one orderbook snapshot."""
        now = snap.timestamp
        ts_utc = datetime.fromtimestamp(now, tz=timezone.utc)
        alerts: list[AlertEvent] = []

        # Rolling depth baseline (computed from prior observations before appending current)
        depth_hist = self._depth_history.setdefault(meta.token_id, deque(maxlen=2000))
        depth_cutoff = now - self.thresholds.depth_baseline_window_sec
        while depth_hist and depth_hist[0][0] < depth_cutoff:
            depth_hist.popleft()

        baseline_depth = (
            statistics.median(d for _, d in depth_hist)
            if depth_hist
            else snap.total_depth_usd
        )

        # 1. Spread Alert (absolute cents + tail-price guard)
        if (
            snap.best_bid is not None
            and snap.best_ask is not None
            and snap.spread_cents is not None
            and snap.mid_price is not None
        ):
            in_tail = (
                snap.mid_price < self.thresholds.tail_min_mid
                or snap.mid_price > self.thresholds.tail_max_mid
            )
            if (not in_tail or self.thresholds.allow_tail_markets) and (
                snap.spread_cents >= self.thresholds.spread_cents
            ):
                if self._can_fire(meta.token_id, AlertType.SPREAD, now):
                    self._mark_fired(meta.token_id, AlertType.SPREAD, now)
                    alerts.append(
                        AlertEvent(
                            alert_type=AlertType.SPREAD,
                            market_name=meta.market_name,
                            token_id=meta.token_id,
                            side=meta.side,
                            best_bid=snap.best_bid,
                            best_ask=snap.best_ask,
                            spread_cents=snap.spread_cents,
                            depth_before_usd=round(baseline_depth, 2),
                            depth_after_usd=snap.total_depth_usd,
                            depth_band_cents=snap.band_cents,
                            btc_price=btc.price,
                            btc_change_pct=btc.change_pct,
                            wire_latency_ms=wire_latency_ms,
                            proc_latency_ms=proc_latency_ms,
                            detail=(
                                f"Spread widened to {snap.spread_cents:.2f}¢ "
                                f"(threshold {self.thresholds.spread_cents:.2f}¢, mid {snap.mid_price:.3f})"
                            ),
                            triggered_at=ts_utc,
                        )
                    )

        # 2. Liquidity Alert (real executable USD depth within ±band_cents)
        if depth_hist and baseline_depth >= self.thresholds.depth_min_baseline_usd:
            drop_pct = ((baseline_depth - snap.total_depth_usd) / baseline_depth) * 100.0
            if drop_pct >= self.thresholds.depth_drop_pct:
                if self._can_fire(meta.token_id, AlertType.LIQUIDITY, now):
                    self._mark_fired(meta.token_id, AlertType.LIQUIDITY, now)
                    alerts.append(
                        AlertEvent(
                            alert_type=AlertType.LIQUIDITY,
                            market_name=meta.market_name,
                            token_id=meta.token_id,
                            side=meta.side,
                            best_bid=snap.best_bid,
                            best_ask=snap.best_ask,
                            spread_cents=snap.spread_cents,
                            depth_before_usd=round(baseline_depth, 2),
                            depth_after_usd=snap.total_depth_usd,
                            depth_band_cents=snap.band_cents,
                            btc_price=btc.price,
                            btc_change_pct=btc.change_pct,
                            wire_latency_ms=wire_latency_ms,
                            proc_latency_ms=proc_latency_ms,
                            detail=(
                                f"Executable ±{snap.band_cents:g}¢ depth dropped {drop_pct:.1f}% "
                                f"(threshold {self.thresholds.depth_drop_pct:g}%)"
                            ),
                            triggered_at=ts_utc,
                        )
                    )
        depth_hist.append((now, snap.total_depth_usd))

        # 3. Probability Movement Alert (rolling mid-price window)
        if snap.mid_price is not None:
            mid_hist = self._mid_history.setdefault(meta.token_id, deque(maxlen=4000))
            mid_cutoff = now - self.thresholds.prob_window_sec
            while mid_hist and mid_hist[0][0] < mid_cutoff:
                mid_hist.popleft()

            if mid_hist:
                # Compare against the extreme point in the rolling window
                ref_mid = max(
                    (m for _, m in mid_hist),
                    key=lambda m: abs(snap.mid_price - m),
                )
                delta_cents = (snap.mid_price - ref_mid) * 100.0
                if abs(delta_cents) >= self.thresholds.prob_move_cents:
                    if self._can_fire(meta.token_id, AlertType.PROB_MOVE, now):
                        self._mark_fired(meta.token_id, AlertType.PROB_MOVE, now)
                        sign = "+" if delta_cents > 0 else ""
                        alerts.append(
                            AlertEvent(
                                alert_type=AlertType.PROB_MOVE,
                                market_name=meta.market_name,
                                token_id=meta.token_id,
                                side=meta.side,
                                best_bid=snap.best_bid,
                                best_ask=snap.best_ask,
                                spread_cents=snap.spread_cents,
                                depth_before_usd=round(baseline_depth, 2),
                                depth_after_usd=snap.total_depth_usd,
                                depth_band_cents=snap.band_cents,
                                btc_price=btc.price,
                                btc_change_pct=btc.change_pct,
                                wire_latency_ms=wire_latency_ms,
                                proc_latency_ms=proc_latency_ms,
                                detail=(
                                    f"Mid moved {sign}{delta_cents:.2f}¢ in ≤{int(self.thresholds.prob_window_sec)}s "
                                    f"({ref_mid:.3f} → {snap.mid_price:.3f}, threshold {self.thresholds.prob_move_cents:g}¢)"
                                ),
                                triggered_at=ts_utc,
                            )
                        )
            mid_hist.append((now, snap.mid_price))

        return alerts
