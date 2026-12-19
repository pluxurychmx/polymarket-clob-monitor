"""Tests for separate BID/ASK depth alerts and settings persistence."""

import json

import pytest

from polymarket_monitor.alerts import AlertEngine
from polymarket_monitor.config import AlertThresholds
from polymarket_monitor.models import AlertType, BinanceTicker, OrderBookSnapshot, TokenMeta
from polymarket_monitor.orderbook import OrderBook
from polymarket_monitor.settings_store import load_settings, save_settings


def _snap(bid_usd, ask_usd, ts):
    return OrderBookSnapshot("t", 0.50, 0.52, 2.0, 0.51, bid_usd, ask_usd, bid_usd + ask_usd, 2.0, 3, 3, ts)


def test_orderbook_separate_bid_ask_depth():
    ob = OrderBook("t")
    ob.apply_book_snapshot(
        bids=[{"price": "0.50", "size": "1000"}, {"price": "0.40", "size": "5000"}],
        asks=[{"price": "0.52", "size": "100"}],
    )
    snap = ob.snapshot(band_cents=2.0, now=1.0)
    assert snap.bid_depth_usd == pytest.approx(500.0)  # 0.40 level is outside ±2¢
    assert snap.ask_depth_usd == pytest.approx(52.0)


def test_one_sided_ask_drop_fires_even_if_total_depth_stable():
    eng = AlertEngine(AlertThresholds(spread_cents=10, depth_drop_pct=40, depth_min_baseline_usd=100))
    btc = BinanceTicker()
    meta = TokenMeta("t", "M", "YES")
    assert eng.evaluate(meta, _snap(1000, 500, 1000.0), btc) == []
    # bid grows +250, ask drops -50%: total unchanged (1500), ask-side alert must still fire
    alerts = eng.evaluate(meta, _snap(1250, 250, 1001.0), btc)
    assert [a.alert_type for a in alerts] == [AlertType.LIQUIDITY]
    a = alerts[0]
    assert "ASK -50.0%" in a.detail and "BID" not in a.detail
    assert a.ask_depth_before_usd == pytest.approx(500) and a.ask_depth_after_usd == pytest.approx(250)
    assert a.bid_depth_before_usd == pytest.approx(1000) and a.bid_depth_after_usd == pytest.approx(1250)
    assert a.t_proc_done >= a.t_recv


def test_settings_persist_roundtrip(tmp_path):
    path = tmp_path / ".runtime_settings.json"
    th = AlertThresholds()
    assert th.update_setting("spread_cents", 2.5)[0]
    assert th.update_setting("cooldown_sec", 45)[0]
    save_settings(th, path)
    assert json.loads(path.read_text())["spread_cents"] == 2.5

    fresh = AlertThresholds()
    assert load_settings(fresh, path)
    assert fresh.spread_cents == 2.5 and fresh.cooldown_sec == 45
    assert fresh.allow_tail_markets is False


def test_settings_load_ignores_corrupt_file(tmp_path):
    path = tmp_path / ".runtime_settings.json"
    path.write_text("{not json")
    th = AlertThresholds()
    assert load_settings(th, path) is False
    assert th.spread_cents == 3.0


@pytest.mark.asyncio
async def test_clob_duplicate_price_change_seq_is_skipped():
    from polymarket_monitor.feeds import PolymarketCLOBFeed

    async def on_alert(_):
        pass

    feed = PolymarketCLOBFeed("wss://x.invalid", [TokenMeta("t", "M", "YES")],
                              AlertEngine(AlertThresholds(spread_cents=10)), BinanceTicker(), on_alert)
    await feed._handle_event({"event_type": "book", "asset_id": "t", "seq": 99, "timestamp": "1000",
                              "bids": [{"price": "0.50", "size": "100"}], "asks": [{"price": "0.52", "size": "100"}]},
                             1001.0, 0.0)
    pc = {"event_type": "price_change", "timestamp": "1100",
          "price_changes": [{"asset_id": "t", "price": "0.51", "size": "50", "side": "BUY", "seq": 11}]}
    await feed._handle_event(pc, 1101.0, 0.0)
    await feed._handle_event(pc, 1102.0, 0.0)  # replay after reconnect
    assert feed.duplicates_skipped == 1
    assert feed.books["t"].bids[0.51] == 50
