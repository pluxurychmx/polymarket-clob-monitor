"""Unit tests for Spread, Liquidity, Probability Movement alerts and cooldown dedup."""

import pytest

from polymarket_monitor.alerts import AlertEngine
from polymarket_monitor.config import AlertThresholds
from polymarket_monitor.feeds import PolymarketCLOBFeed
from polymarket_monitor.models import AlertType, BinanceTicker, OrderBookSnapshot, TokenMeta


def _meta(token_id: str = "tok-yes", side: str = "YES") -> TokenMeta:
    return TokenMeta(token_id=token_id, market_name="Will BTC reach $100k?", side=side)


def _snap(
    token_id: str = "tok-yes",
    bid: float = 0.50,
    ask: float = 0.52,
    depth_usd: float = 500.0,
    ts: float = 1000.0,
) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        token_id=token_id,
        best_bid=bid,
        best_ask=ask,
        spread_cents=round((ask - bid) * 100.0, 4),
        mid_price=(bid + ask) / 2.0,
        bid_depth_usd=depth_usd / 2.0,
        ask_depth_usd=depth_usd / 2.0,
        total_depth_usd=depth_usd,
        band_cents=2.0,
        bid_levels=5,
        ask_levels=5,
        timestamp=ts,
    )


def _btc() -> BinanceTicker:
    t = BinanceTicker()
    t.record(price=95000.0, local_ts=1000.0, event_ms=999900)
    return t


def test_spread_alert_and_tail_price_guard():
    engine = AlertEngine(AlertThresholds(spread_cents=3.0, cooldown_sec=60.0))
    btc = _btc()

    # 2¢ spread -> no alert
    assert engine.evaluate(_meta(), _snap(bid=0.50, ask=0.52, ts=1000.0), btc) == []

    # 4¢ spread in central range -> fires SPREAD
    alerts = engine.evaluate(_meta(), _snap(bid=0.49, ask=0.53, ts=1001.0), btc)
    assert len(alerts) == 1
    assert alerts[0].alert_type == AlertType.SPREAD
    assert alerts[0].spread_cents == pytest.approx(4.0)

    # Low tail market (mid=0.03 < 0.05) with 4¢ spread -> suppressed by tail guard
    low_tail = engine.evaluate(_meta("tok-low"), _snap("tok-low", bid=0.01, ask=0.05, ts=1002.0), btc)
    assert low_tail == []

    # High tail market (mid=0.97 > 0.95) with 4¢ spread -> suppressed by tail guard
    high_tail = engine.evaluate(_meta("tok-high"), _snap("tok-high", bid=0.95, ask=0.99, ts=1003.0), btc)
    assert high_tail == []

    # Explicit override allows tail markets
    engine_tail = AlertEngine(AlertThresholds(spread_cents=3.0, allow_tail_markets=True))
    override_alerts = engine_tail.evaluate(
        _meta("tok-low"), _snap("tok-low", bid=0.01, ask=0.05, ts=1004.0), btc
    )
    assert len(override_alerts) == 1
    assert override_alerts[0].alert_type == AlertType.SPREAD


def test_liquidity_alert_real_depth_drop_and_min_baseline():
    engine = AlertEngine(
        AlertThresholds(
            spread_cents=10.0,
            depth_drop_pct=40.0,
            depth_min_baseline_usd=100.0,
            cooldown_sec=60.0,
        )
    )
    btc = _btc()

    # Establish $1000 baseline
    assert engine.evaluate(_meta(), _snap(depth_usd=1000.0, ts=1000.0), btc) == []
    assert engine.evaluate(_meta(), _snap(depth_usd=980.0, ts=1001.0), btc) == []

    # 20% drop -> no alert
    assert engine.evaluate(_meta(), _snap(depth_usd=800.0, ts=1002.0), btc) == []

    # Drop to $500 (~49% below median baseline ~980) -> fires LIQUIDITY
    alerts = engine.evaluate(_meta(), _snap(depth_usd=500.0, ts=1003.0), btc)
    assert len(alerts) == 1
    assert alerts[0].alert_type == AlertType.LIQUIDITY
    assert alerts[0].depth_before_usd >= 900.0
    assert alerts[0].depth_after_usd == pytest.approx(500.0)

    # Low baseline (< $100) must NOT fire even on 80% drop
    assert engine.evaluate(_meta("tok-thin"), _snap("tok-thin", depth_usd=80.0, ts=1000.0), btc) == []
    assert engine.evaluate(_meta("tok-thin"), _snap("tok-thin", depth_usd=10.0, ts=1001.0), btc) == []


@pytest.mark.asyncio
async def test_last_trade_price_noise_does_not_trigger_liquidity_alert():
    """Confirm last_trade_price events never falsely trigger orderbook depth alerts."""
    fired = []

    async def on_alert(ev):
        fired.append(ev)

    meta = _meta("tok-yes", "YES")
    engine = AlertEngine(AlertThresholds(spread_cents=10.0, depth_drop_pct=40.0, depth_min_baseline_usd=100.0))
    feed = PolymarketCLOBFeed(
        ws_url="wss://example.invalid",
        tokens=[meta],
        alert_engine=engine,
        btc_ticker=_btc(),
        on_alert=on_alert,
    )

    # Initial book snapshot establishes $500 depth
    await feed._handle_event(
        {
            "event_type": "book",
            "asset_id": "tok-yes",
            "timestamp": "1000000",
            "bids": [{"price": "0.50", "size": "500"}],
            "asks": [{"price": "0.51", "size": "500"}],
        },
        recv_wall_ms=1000010.0,
        t_proc_start=0.0,
    )
    assert len(fired) == 0
    depth_before = feed.snapshots["tok-yes"].total_depth_usd

    # Noisy last_trade_price event at extreme price must NOT touch book or fire alert
    await feed._handle_event(
        {
            "event_type": "last_trade_price",
            "asset_id": "tok-yes",
            "price": "0.10",
            "size": "1",
            "timestamp": "1001000",
        },
        recv_wall_ms=1001010.0,
        t_proc_start=0.0,
    )
    assert len(fired) == 0
    assert feed.snapshots["tok-yes"].total_depth_usd == depth_before


def test_probability_movement_alert_and_window_expiry():
    engine = AlertEngine(
        AlertThresholds(
            spread_cents=10.0,
            prob_move_cents=5.0,
            prob_window_sec=60.0,
            cooldown_sec=60.0,
        )
    )
    btc = _btc()

    # Initial mid 0.50 at t=1000
    assert engine.evaluate(_meta(), _snap(bid=0.49, ask=0.51, ts=1000.0), btc) == []
    # Small move +2¢ at t=1010 -> no alert
    assert engine.evaluate(_meta(), _snap(bid=0.51, ask=0.53, ts=1010.0), btc) == []
    # +6¢ move from 0.50 -> 0.56 at t=1030 (within 60s) -> fires PROB_MOVE
    alerts = engine.evaluate(_meta(), _snap(bid=0.55, ask=0.57, ts=1030.0), btc)
    assert len(alerts) == 1
    assert alerts[0].alert_type == AlertType.PROB_MOVE
    assert "+6.00¢" in alerts[0].detail

    # Slow drift after window expires: t=1200 (0.50) -> t=1265 (0.56, >60s later) -> no alert
    engine2 = AlertEngine(AlertThresholds(spread_cents=10.0, prob_move_cents=5.0, prob_window_sec=60.0))
    assert engine2.evaluate(_meta(), _snap(bid=0.49, ask=0.51, ts=1200.0), btc) == []
    assert engine2.evaluate(_meta(), _snap(bid=0.55, ask=0.57, ts=1265.0), btc) == []


def test_cooldown_deduplication_per_token_and_alert_type():
    engine = AlertEngine(AlertThresholds(spread_cents=3.0, prob_move_cents=5.0, cooldown_sec=60.0))
    btc = _btc()

    # First SPREAD alert on YES fires at t=1000
    a1 = engine.evaluate(_meta("tok-yes", "YES"), _snap("tok-yes", bid=0.48, ask=0.52, ts=1000.0), btc)
    assert [a.alert_type for a in a1] == [AlertType.SPREAD]

    # Duplicate SPREAD on YES at t=1030 -> suppressed by 60s cooldown
    a2 = engine.evaluate(_meta("tok-yes", "YES"), _snap("tok-yes", bid=0.48, ask=0.52, ts=1030.0), btc)
    assert a2 == []

    # Different token (NO) at t=1031 -> fires independently
    a3 = engine.evaluate(_meta("tok-no", "NO"), _snap("tok-no", bid=0.48, ask=0.52, ts=1031.0), btc)
    assert [a.alert_type for a in a3] == [AlertType.SPREAD]

    # Different alert type (PROB_MOVE) on YES at t=1032 -> fires independently
    a4 = engine.evaluate(_meta("tok-yes", "YES"), _snap("tok-yes", bid=0.55, ask=0.59, ts=1032.0), btc)
    assert [a.alert_type for a in a4] == [AlertType.PROB_MOVE]

    # After 60s cooldown expires (t=1061), SPREAD on YES can fire again
    a5 = engine.evaluate(_meta("tok-yes", "YES"), _snap("tok-yes", bid=0.55, ask=0.59, ts=1061.0), btc)
    assert [a.alert_type for a in a5] == [AlertType.SPREAD]
