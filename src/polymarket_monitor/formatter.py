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
    end_ts: float | None = None,
    now: float | None = None,
) -> str:
    """Format /markets output showing live orderbook metrics and Binance context."""
    lines = ["Tracked Polymarket CLOB Markets:"]
    if mode_note:
        lines.append(mode_note)
    left = format_time_left(end_ts, now)
    if left:
        lines.append(left)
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


def format_time_left(end_ts: float | None, now: float | None = None) -> str:
    """Human-readable time left until the current market window closes."""
    if end_ts is None:
        return ""
    import time as _time

    remaining = end_ts - (now if now is not None else _time.time())
    if remaining <= 0:
        return "Window: ended, rolling over to the next market..."
    mins, secs = divmod(int(remaining), 60)
    return f"Window closes in: {mins}m {secs:02d}s"


def alert_summary_line(th: AlertThresholds) -> str:
    return (
        f"3 alerts: spread widening (>= {th.spread_cents:g}¢) | BID or ASK observed ±{th.depth_band_cents:g}¢ "
        f"depth drop (>= {th.depth_drop_pct:g}% vs rolling baseline) | sharp probability move "
        f"(>= {th.prob_move_cents:g}¢ mid in {int(th.prob_window_sec)}s)."
    )


def format_onboarding(
    tokens: list[TokenMeta],
    snapshots: dict[str, OrderBookSnapshot],
    btc: BinanceTicker,
    thresholds: AlertThresholds,
    mode_note: str = "",
    end_ts: float | None = None,
    now: float | None = None,
) -> str:
    """Instant /start reply: current market, live snapshot, alert summary, commands."""
    lines = ["Polymarket CLOB Microstructure Monitor (Public Demo)",
             "You are subscribed to live alerts. Read-only public feeds, no keys.", ""]
    if tokens:
        t0 = tokens[0]
        slug = f" [{t0.market_slug}]" if t0.market_slug else ""
        lines.append(f"Monitoring now: {t0.market_name}{slug}")
    else:
        lines.append("Monitoring now: selecting market...")
    left = format_time_left(end_ts, now)
    if left:
        lines.append(left)
    if mode_note:
        lines.append(mode_note)

    lines.append("")
    lines.append("Live snapshot:")
    for meta in tokens:
        snap = snapshots.get(meta.token_id)
        if snap is None or snap.best_bid is None or snap.best_ask is None:
            lines.append(f"- {meta.side}: waiting for orderbook snapshot...")
            continue
        lines.append(
            f"- {meta.side}: mid {snap.mid_price:.3f} | bid {snap.best_bid:.3f} / ask {snap.best_ask:.3f} | "
            f"spread {snap.spread_cents:.2f}¢"
        )
        lines.append(
            f"  Bid depth (±{snap.band_cents:g}¢): ${snap.bid_depth_usd:,.2f} | "
            f"Ask depth (±{snap.band_cents:g}¢): ${snap.ask_depth_usd:,.2f}"
        )
    if btc.price is not None:
        chg = f" ({btc.change_pct:+.2f}% 60s)" if btc.change_pct is not None else ""
        lines.append(f"Binance BTCUSDT: ${btc.price:,.2f}{chg}")
    else:
        lines.append("Binance BTCUSDT: connecting...")

    lines += [
        "",
        alert_summary_line(thresholds),
        "Observed ±2¢ depth = resting orders seen in the book, not guaranteed executable volume.",
        "",
        "Commands:",
        "/status - live snapshot of the current market",
        "/samples - [SAMPLE] examples of all 3 alert types",
        "/settings - view alert thresholds",
        "/stop - pause alerts for this chat",
    ]
    return "\n".join(lines)


def format_samples(th: AlertThresholds) -> str:
    """[SAMPLE] alerts rendered with the exact real alert layout (illustrative values)."""
    from datetime import datetime, timezone

    base = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    name = "Bitcoin Up or Down - 5m window (example)"

    def ev(kind, side, bid, ask, spread, bb, ba, ab, aa, detail, off):
        return AlertEvent(
            alert_type=kind, market_name=name, token_id="sample", side=side,
            best_bid=bid, best_ask=ask, spread_cents=spread,
            depth_before_usd=bb, depth_after_usd=ba, depth_band_cents=th.depth_band_cents,
            bid_depth_before_usd=bb, bid_depth_after_usd=ba,
            ask_depth_before_usd=ab, ask_depth_after_usd=aa,
            btc_price=46500.0, btc_change_pct=-0.04, wire_latency_ms=120.0, proc_latency_ms=0.45,
            detail=detail, t_recv=base.timestamp() + off, t_proc_done=base.timestamp() + off + 0.0005,
            triggered_at=base.replace(second=off),
        )

    spread_bid, spread_ask = 0.47, 0.47 + th.spread_cents / 100.0 + 0.01
    samples = [
        ("1/3 Spread widening", ev(
            AlertType.SPREAD, "UP", spread_bid, spread_ask, round((spread_ask - spread_bid) * 100, 2),
            1450.0, 1380.0, 1320.0, 1290.0,
            f"Spread {(spread_ask - spread_bid) * 100:.2f}¢ >= threshold {th.spread_cents:g}¢", 5)),
        ("2/3 Observed BID depth drop", ev(
            AlertType.LIQUIDITY, "UP", 0.52, 0.53, 1.0, 2400.0, 2400.0 * (1 - (th.depth_drop_pct + 15) / 100),
            1800.0, 1760.0,
            f"Observed ±{th.depth_band_cents:g}¢ depth dropped: BID -{th.depth_drop_pct + 15:.1f}% (threshold {th.depth_drop_pct:g}%)", 11)),
        ("3/3 Observed ASK depth drop", ev(
            AlertType.LIQUIDITY, "DOWN", 0.41, 0.42, 1.0, 1500.0, 1620.0,
            2100.0, 2100.0 * (1 - (th.depth_drop_pct + 8) / 100),
            f"Observed ±{th.depth_band_cents:g}¢ depth dropped: ASK -{th.depth_drop_pct + 8:.1f}% (threshold {th.depth_drop_pct:g}%)", 17)),
        ("Sharp probability move", ev(
            AlertType.PROB_MOVE, "UP", 0.60, 0.61, 1.0, 1900.0, 1700.0, 2200.0, 900.0,
            f"Mid moved +{th.prob_move_cents + 1:g}.00¢ in ≤{int(th.prob_window_sec)}s (0.545 → {0.545 + (th.prob_move_cents + 1) / 100:.3f}, threshold {th.prob_move_cents:g}¢)", 23)),
    ]
    out = ["[SAMPLE] Example alerts - illustrative values, NOT live events.",
           "Layout is identical to real alerts. BID and ASK depth drops are separate alerts.", ""]
    labels = ["1/4", "2/4", "3/4", "4/4"]
    for lab, (_, e) in zip(labels, samples):
        out.append(f"[SAMPLE {lab}]")
        out.append(format_alert(e))
        out.append("")
    out.append("Real alerts arrive automatically while you are subscribed (/stop to pause).")
    return "\n".join(out)
