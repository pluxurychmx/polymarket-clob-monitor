"""Tests for multi-user subscriptions, /start onboarding and /samples."""

import json
import time

from polymarket_monitor.config import AlertThresholds
from polymarket_monitor.models import BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta
from polymarket_monitor.settings_store import load_subscribers, save_settings
from polymarket_monitor.telegram_bot import TelegramBotClient, chat_hash


def _bot(tmp_path, default_chat_id="", persist=True):
    tokens = [TokenMeta("u", "Bitcoin Up or Down - December 20, 6:05AM-6:10AM ET", "UP", "btc-updown-5m-1797764700"),
              TokenMeta("d", "Bitcoin Up or Down - December 20, 6:05AM-6:10AM ET", "DOWN", "btc-updown-5m-1797764700")]
    snaps = {
        "u": OrderBookSnapshot("u", 0.52, 0.53, 1.0, 0.525, 2400.0, 1800.0, 4200.0, 2.0, 5, 5, time.time()),
        "d": OrderBookSnapshot("d", 0.47, 0.48, 1.0, 0.475, 1800.0, 2400.0, 4200.0, 2.0, 5, 5, time.time()),
    }
    btc = BinanceTicker()
    btc.record(46500.0, local_ts=time.time())
    return TelegramBotClient(
        token="dummy", default_chat_id=default_chat_id, thresholds=AlertThresholds(),
        get_tokens=lambda: tokens, get_snapshots=lambda: snaps, btc_ticker=btc,
        pm_latency=LatencyStats(), bn_latency=LatencyStats(),
        get_mode_note=lambda: "mode=auto -> live 5m BTC Up/Down market",
        persist_settings=persist, get_market_end_ts=lambda: time.time() + 125,
        settings_path=tmp_path / ".runtime_settings.json",
    )


def test_multi_user_subscribe_unsubscribe_persisted(tmp_path):
    bot = _bot(tmp_path)
    bot.handle_command("/start", "111")
    bot.handle_command("/start", "222")
    bot.handle_command("/start@PolymarketClobDemoBot", "333")
    assert bot.subscribers == {"111", "222", "333"}

    bot.handle_command("/stop", "222")
    assert bot.subscribers == {"111", "333"}
    subs, seen = load_subscribers(tmp_path / ".runtime_settings.json")
    assert subs == {"111", "333"} and seen == {"111", "222", "333"}

    # restart: subscriptions survive, and saving thresholds keeps them
    save_settings(bot.thresholds, tmp_path / ".runtime_settings.json")
    bot2 = _bot(tmp_path)
    assert bot2.subscribers == {"111", "333"} and bot2.seen_users == {"111", "222", "333"}

    bot2.handle_command("/start", "222")  # resubscribe
    assert bot2.subscribers == {"111", "222", "333"}
    assert "not subscribed" in bot2.handle_command("/stop", "999")


def test_start_onboarding_shows_market_snapshot_alerts_commands(tmp_path):
    bot = _bot(tmp_path)
    reply = bot.handle_command("/start", "111")
    assert "Monitoring now: Bitcoin Up or Down - December 20, 6:05AM-6:10AM ET [btc-updown-5m-1797764700]" in reply
    assert "Window closes in: 2m" in reply
    assert "- UP: mid 0.525 | bid 0.520 / ask 0.530 | spread 1.00¢" in reply
    assert "Bid depth (±2¢): $2,400.00 | Ask depth (±2¢): $1,800.00" in reply
    assert "Binance BTCUSDT: $46,500.00" in reply
    assert "3 alerts: spread widening" in reply and "BID or ASK" in reply and "probability move" in reply
    for c in ("/status", "/samples", "/settings", "/stop"):
        assert c in reply


def test_status_and_settings_work_for_any_user(tmp_path):
    bot = _bot(tmp_path)
    for cid in ("111", "222"):
        bot.handle_command("/start", cid)
        st = bot.handle_command("/status", cid)
        assert "Tracked Polymarket CLOB Markets" in st and "Window closes in" in st
        assert "spread_cents: 3¢" in bot.handle_command("/settings", cid)
    # no owner configured -> any user may tune the shared demo thresholds
    assert bot.handle_command("/settings spread_cents 2.5", "222").startswith("OK:")
    data = json.loads((tmp_path / ".runtime_settings.json").read_text())
    assert data["spread_cents"] == 2.5 and sorted(data["subscribers"]) == ["111", "222"]


def test_owner_only_threshold_changes_when_owner_configured(tmp_path):
    bot = _bot(tmp_path, default_chat_id="owner")
    assert "reserved for the owner" in bot.handle_command("/settings spread_cents 2", "prospect")
    assert bot.thresholds.spread_cents == 3.0
    assert bot.handle_command("/settings spread_cents 2", "owner").startswith("OK:")


def test_samples_show_all_alert_types_in_real_layout(tmp_path):
    bot = _bot(tmp_path)
    out = bot.handle_command("/samples", "111")
    assert out.startswith("[SAMPLE]")
    assert out.count("[SAMPLE ") == 4
    for h in ("[SPREAD ALERT]", "[LIQUIDITY DROP]", "[PROBABILITY SHIFT]"):
        assert h in out
    assert "BID -" in out and "ASK -" in out
    assert "Top of Book:" in out and "Binance BTCUSDT:" in out
    assert len(out) < 4000


def test_start_events_logged_with_hash_not_raw_id(tmp_path, caplog):
    bot = _bot(tmp_path)
    with caplog.at_level("INFO"):
        bot.handle_command("/start", "55512345")
        bot.handle_command("/start", "55512345")
    msgs = [r.getMessage() for r in caplog.records if "DEMO_START" in r.getMessage()]
    assert len(msgs) == 2
    assert "55512345" not in " ".join(msgs)
    assert chat_hash("55512345") in msgs[0]
    assert "first_time=true" in msgs[0] and "first_time=false" in msgs[1]
    assert "unique_users_seen=1" in msgs[1]
