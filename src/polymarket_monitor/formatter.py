"""Human-readable formatting for Telegram messages and dry-run console output."""

from __future__ import annotations

from datetime import datetime, timezone

from .config import AlertThresholds
from .models import AlertEvent, AlertType, BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta

ALERT_HEADERS = {
    AlertType.SPREAD: "[SPREAD ALERT]",
    AlertType.LIQUIDITY: "[LIQUIDITY DROP]",
    AlertType.PROB_MOVE: "[PROBABILITY SHIFT]",
}


def _pct_change(before: float, after: float) -> str:
    if before <= 0:
        return "n/a"
    return f"{((after - before) / before) * 100.0:+.1f}%"


def fmt_ts(epoch: float | None) -> str:
    if not epoch:
        return "n/a"
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%H:%M:%S.%f")[:-3] + " UTC"


def format_alert(event: AlertEvent, t_tg_sent: float | None = None) -> str:
    """Format a structured AlertEvent for Telegram or stdout."""
    header = ALERT_HEADERS.get(event.alert_type, f"[{event.alert_type.value}]")
    bid_str = f"{event.best_bid:.3f}" if event.best_bid is not None else "n/a"
    ask_str = f"{event.best_ask:.3f}" if event.best_ask is not None else "n/a"
    spread_str = f"{event.spread_cents:.2f}¢" if event.spread_cents is not None else "n/a"

    if event.btc_price is not None:
        chg = f" ({event.btc_change_pct:+.2f}% 60s)" if event.btc_change_pct is not None else ""
        btc_str = f"${event.btc_price:,.2f}{chg}"
    else:
        btc_str = "connecting..."

    wire_str = f"{event.wire_latency_ms:.1f}ms" if event.wire_latency_ms is not None else "n/a"
    band = f"±{event.depth_band_cents:g}¢"
    book_update = event.triggered_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"
    lines = [
        f"{header} {event.market_name} ({event.side})",
        f"Reason: {event.detail}",
        f"Top of Book: bid {bid_str} / ask {ask_str} | spread {spread_str}",
        (
            f"Bid depth ({band}): ${event.bid_depth_before_usd:,.2f} -> ${event.bid_depth_after_usd:,.2f} "
            f"({_pct_change(event.bid_depth_before_usd, event.bid_depth_after_usd)})"
        ),
        (
            f"Ask depth ({band}): ${event.ask_depth_before_usd:,.2f} -> ${event.ask_depth_after_usd:,.2f} "
            f"({_pct_change(event.ask_depth_before_usd, event.ask_depth_after_usd)})"
        ),
        f"Last book update: {book_update}",
        f"Binance BTCUSDT: {btc_str}",
        f"Latency: wire {wire_str} (raw, incl. clock offset) | local proc {event.proc_latency_ms:.3f}ms",
    ]
    if t_tg_sent is not None:
        lines.append(
            f"t_recv {fmt_ts(event.t_recv)} | t_proc_done {fmt_ts(event.t_proc_done)} | "
            f"t_tg_sent {fmt_ts(t_tg_sent)} | recv->send {(t_tg_sent - event.t_recv) * 1000.0:.1f}ms"
        )
    return "\n".join(lines)


def format_timestamps_log(event: AlertEvent, t_tg_sent: float | None) -> str:
    """One-line telemetry log with the 3 alert timestamps."""
    sent = fmt_ts(t_tg_sent) if t_tg_sent is not None else "n/a(not sent: dry-run or no chat_id yet)"
    end = t_tg_sent if t_tg_sent is not None else event.t_proc_done
    return (
        f"TIMESTAMPS {event.alert_type.value} {event.side}: t_recv={fmt_ts(event.t_recv)} "
        f"t_proc_done={fmt_ts(event.t_proc_done)} t_tg_sent={sent} "
        f"recv->proc={(event.t_proc_done - event.t_recv) * 1000.0:.2f}ms"
        + (f" recv->send={(end - event.t_recv) * 1000.0:.2f}ms" if t_tg_sent is not None else "")
    )


def format_markets_status(
    tokens: list[TokenMeta],
    snapshots: dict[str, OrderBookSnapshot],
    btc: BinanceTicker,
    pm_latency: LatencyStats,
    bn_latency: LatencyStats,
    mode_note: str = "",
) -> str:
    """Format /markets output showing live orderbook metrics and Binance context."""
    lines = ["Tracked Polymarket CLOB Markets:"]
    if mode_note:
        lines.append(mode_note)
    for meta in tokens:
        snap = snapshots.get(meta.token_id)
        if snap is None or snap.best_bid is None or snap.best_ask is None:
            lines.append(f"- {meta.market_name} ({meta.side}): waiting for orderbook snapshot...")
            continue
        book_ts = datetime.fromtimestamp(snap.timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines.append(
            f"- {meta.market_name} ({meta.side})\n"
            f"  Bid/Ask: {snap.best_bid:.3f} / {snap.best_ask:.3f} | "
            f"Spread: {snap.spread_cents:.2f}¢ | Mid: {snap.mid_price:.3f}\n"
            f"  Bid depth (±{snap.band_cents:g}¢): ${snap.bid_depth_usd:,.2f} | "
            f"Ask depth (±{snap.band_cents:g}¢): ${snap.ask_depth_usd:,.2f}\n"
            f"  Levels: {snap.bid_levels}b/{snap.ask_levels}a | Last book update: {book_ts}"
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
        f"(raw wire med {pm_s['wire_median_ms']}ms, local proc med {pm_s['proc_median_ms']}ms) | "
        f"Binance {bn_s['events']} tr (raw wire med {bn_s['wire_median_ms']}ms)"
    )
    return "\n".join(lines)


def format_settings(thresholds: AlertThresholds) -> str:
    """Format /settings output with current thresholds and update instructions."""
    return "\n".join(
        [
            "Current Alert Settings (persisted locally):",
            f"- spread_cents: {thresholds.spread_cents:g}¢ (tail guard: {thresholds.tail_min_mid:.2f}..{thresholds.tail_max_mid:.2f}, allow_tail={thresholds.allow_tail_markets})",
            f"- depth_drop_pct: {thresholds.depth_drop_pct:g}% (band ±{thresholds.depth_band_cents:g}¢ per side, min baseline ${thresholds.depth_min_baseline_usd:g})",
            f"- prob_move_cents: {thresholds.prob_move_cents:g}¢ (window {int(thresholds.prob_window_sec)}s)",
            f"- cooldown_sec: {int(thresholds.cooldown_sec)}s",
            "",
            "Update live via: /settings <key> <value>",
            "Example: /settings spread_cents 2.5",
        ]
    )
