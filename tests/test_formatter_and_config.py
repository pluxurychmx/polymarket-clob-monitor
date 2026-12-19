"""Unit tests for alert formatting, Telegram command routing, and BinanceTicker."""

from datetime import datetime, timezone
import pytest

from polymarket_monitor.config import AlertThresholds
from polymarket_monitor.formatter import format_alert
from polymarket_monitor.models import AlertEvent, AlertType, BinanceTicker, LatencyStats, TokenMeta
from polymarket_monitor.telegram_bot import TelegramBotClient, parse_settings_command


def test_format_alert_contains_required_fields():
    ev = AlertEvent(
        alert_type=AlertType.LIQUIDITY,
        market_name="Will Bitcoin reach $48,000?",
        token_id="tok-yes",
        side="YES",
        best_bid=0.54,
        best_ask=0.56,
        spread_cents=2.0,
        depth_before_usd=1500.0,
        depth_after_usd=720.0,
        depth_band_cents=2.0,
        bid_depth_before_usd=900.0,
        bid_depth_after_usd=300.0,
        ask_depth_before_usd=600.0,
        ask_depth_after_usd=420.0,
        btc_price=47250.5,
        btc_change_pct=-0.35,
        wire_latency_ms=15.2,
        proc_latency_ms=0.142,
        detail="Observed ±2¢ depth dropped: BID -66.7% (threshold 40%)",
        t_recv=1797742800.000,
        t_proc_done=1797742800.0004,
        triggered_at=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc),
    )
    text = format_alert(ev, t_tg_sent=1797742800.250)
    assert "[LIQUIDITY DROP]" in text
    assert "Will Bitcoin reach $48,000? (YES)" in text
    assert "bid 0.540 / ask 0.560 | spread 2.00¢" in text
    assert "Bid depth (±2¢): $900.00 -> $300.00 (-66.7%)" in text
    assert "Ask depth (±2¢): $600.00 -> $420.00 (-30.0%)" in text
    assert "Last book update: 2026-12-20 01:00:00.000 UTC" in text
    assert "recv->send 250.0ms" in text
    assert "guaranteed" not in text.lower()
    assert "$47,250.50 (-0.35% 60s)" in text
    assert "local proc 0.142ms" in text


def test_telegram_commands_and_settings_update():
    thresholds = AlertThresholds()
    tokens = [TokenMeta("tok-1", "Will BTC hit $50k?", "YES")]
    btc = BinanceTicker()
    btc.record(47000.0, local_ts=1000.0)
    btc.record(47470.0, local_ts=1010.0)
    assert btc.change_pct == pytest.approx(1.0)

    bot = TelegramBotClient(
        token="dummy",
        default_chat_id="123",
        thresholds=thresholds,
        get_tokens=lambda: tokens,
        get_snapshots=lambda: {},
        btc_ticker=btc,
        pm_latency=LatencyStats(),
        bn_latency=LatencyStats(),
        get_mode_note=lambda: "mode=auto -> live 5m BTC Up/Down market",
        persist_settings=False,
    )
    assert "5m" in (bot.handle_command("/mode") or "")

    assert "Public Demo" in (bot.handle_command("/start") or "")
    assert "Tracked Polymarket CLOB Markets" in (bot.handle_command("/markets") or "")
    assert "spread_cents: 3¢" in (bot.handle_command("/settings") or "")

    reply_ok = bot.handle_command("/settings spread_cents 2.5") or ""
    assert reply_ok.startswith("OK:")
    assert thresholds.spread_cents == pytest.approx(2.5)

    reply_eq = bot.handle_command("/settings depth_drop_pct=55") or ""
    assert reply_eq.startswith("OK:")
    assert thresholds.depth_drop_pct == pytest.approx(55.0)

    reply_bad = bot.handle_command("/settings spread_cents 999") or ""
    assert reply_bad.startswith("Error:")
    assert thresholds.spread_cents == pytest.approx(2.5)


def test_parse_settings_command():
    assert parse_settings_command("/settings") == (None, None, None)
    assert parse_settings_command("/settings cooldown_sec 90") == ("cooldown_sec", 90.0, None)
    assert parse_settings_command("/settings prob_move_cents=4.5") == ("prob_move_cents", 4.5, None)
    _, _, err = parse_settings_command("/settings spread_cents abc")
    assert err is not None
