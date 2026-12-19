"""Human-readable formatting for Telegram messages and dry-run console output."""

from __future__ import annotations

from .config import AlertThresholds
from .models import AlertEvent, AlertType, BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta

ALERT_HEADERS = {
    AlertType.SPREAD: "[SPREAD ALERT]",
    AlertType.LIQUIDITY: "[LIQUIDITY DROP]",
    AlertType.PROB_MOVE: "[PROBABILITY SHIFT]",
}


def format_alert(event: AlertEvent) -> str:
    """Format a structured AlertEvent for Telegram or stdout."""
    header = ALERT_HEADERS.get(event.alert_type, f"[{event.alert_type.value}]")
    bid_str = f"{event.best_bid:.3f}" if event.best_bid is not None else "n/a"
    ask_str = f"{event.best_ask:.3f}" if event.best_ask is not None else "n/a"
    spread_str = f"{event.spread_cents:.2f}¢" if event.spread_cents is not None else "n/a"

    if event.btc_price is not None:
        chg = (
            f" ({event.btc_change_pct:+.2f}% 60s)"
            if event.btc_change_pct is not None
            else ""
        )
        btc_str = f"${event.btc_price:,.2f}{chg}"
    else:
        btc_str = "connecting..."

    wire_str = (
        f"{event.wire_latency_ms:.1f}ms"
        if event.wire_latency_ms is not None
        else "n/a"
    )
    ts_str = event.triggered_at.strftime("%Y-%m-%d %H:%M:%S UTC")

    lines = [
        f"{header} {event.market_name} ({event.side})",
        f"Reason: {event.detail}",
        f"Top of Book: bid {bid_str} / ask {ask_str} | spread {spread_str}",
        (
            f"Depth (±{event.depth_band_cents:g}¢): "
            f"${event.depth_before_usd:,.2f} -> ${event.depth_after_usd:,.2f}"
        ),
        f"Binance BTCUSDT: {btc_str}",
        f"Latency: wire {wire_str} | local proc {event.proc_latency_ms:.3f}ms",
        f"Time: {ts_str}",
    ]
    return "\n".join(lines)


def format_markets_status(
    tokens: list[TokenMeta],
    snapshots: dict[str, OrderBookSnapshot],
    btc: BinanceTicker,
    pm_latency: LatencyStats,
    bn_latency: LatencyStats,
) -> str:
    """Format /markets output showing live orderbook metrics and Binance context."""
    lines = ["Tracked Polymarket CLOB Markets:"]
    for meta in tokens:
        snap = snapshots.get(meta.token_id)
        if snap is None or snap.best_bid is None or snap.best_ask is None:
            lines.append(f"- {meta.market_name} ({meta.side}): waiting for orderbook snapshot...")
            continue
        lines.append(
            f"- {meta.market_name} ({meta.side})\n"
            f"  Bid/Ask: {snap.best_bid:.3f} / {snap.best_ask:.3f} | "
            f"Spread: {snap.spread_cents:.2f}¢ | Mid: {snap.mid_price:.3f}\n"
            f"  Depth (±{snap.band_cents:g}¢): ${snap.total_depth_usd:,.2f} "
            f"(bid ${snap.bid_depth_usd:,.2f} / ask ${snap.ask_depth_usd:,.2f}) | "
            f"Levels: {snap.bid_levels}b/{snap.ask_levels}a"
        )

    if btc.price is not None:
        chg = f" ({btc.change_pct:+.2f}% 60s)" if btc.change_pct is not None else ""
        lines.append(f"\nBinance BTCUSDT: ${btc.price:,.2f}{chg} [{btc.endpoint or 'ws'}]")
    else:
        lines.append("\nBinance BTCUSDT: connecting...")

    pm_s = pm_latency.summary()
    bn_s = bn_latency.summary()
    lines.append(
        f"Telemetry: CLOB {pm_s['events']} ev "
        f"(wire med {pm_s['wire_median_ms']}ms, proc med {pm_s['proc_median_ms']}ms) | "
        f"Binance {bn_s['events']} tr (wire med {bn_s['wire_median_ms']}ms)"
    )
    return "\n".join(lines)


def format_settings(thresholds: AlertThresholds) -> str:
    """Format /settings output with current thresholds and update instructions."""
    return "\n".join(
        [
            "Current Alert Settings:",
            f"- spread_cents: {thresholds.spread_cents:g}¢ (tail guard: {thresholds.tail_min_mid:.2f}..{thresholds.tail_max_mid:.2f}, allow_tail={thresholds.allow_tail_markets})",
            f"- depth_drop_pct: {thresholds.depth_drop_pct:g}% (band ±{thresholds.depth_band_cents:g}¢, min baseline ${thresholds.depth_min_baseline_usd:g})",
            f"- prob_move_cents: {thresholds.prob_move_cents:g}¢ (window {int(thresholds.prob_window_sec)}s)",
            f"- cooldown_sec: {int(thresholds.cooldown_sec)}s",
            "",
            "Update live via: /settings <key> <value>",
            "Example: /settings spread_cents 2.5",
        ]
    )
