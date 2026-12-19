"""Unit tests for the in-memory L2 OrderBook."""

import pytest

from polymarket_monitor.orderbook import OrderBook


def test_book_snapshot_and_top_of_book():
    ob = OrderBook("tok-yes")
    ob.apply_book_snapshot(
        bids=[
            {"price": "0.45", "size": "100"},
            {"price": "0.50", "size": "200"},
            {"price": "0.48", "size": "150"},
            {"price": "0.49", "size": "0"},  # ignored
        ],
        asks=[
            {"price": "0.55", "size": "300"},
            {"price": "0.52", "size": "250"},
            {"price": "0.53", "size": "100"},
        ],
    )
    snap = ob.snapshot(band_cents=2.0, now=1000.0)
    assert snap.best_bid == pytest.approx(0.50)
    assert snap.best_ask == pytest.approx(0.52)
    assert snap.spread_cents == pytest.approx(2.0)
    assert snap.mid_price == pytest.approx(0.51)
    assert snap.bid_levels == 3
    assert snap.ask_levels == 3

    # ±2¢ bid band: [0.48, 0.50] -> 0.50*200 + 0.48*150 = 100 + 72 = 172 (0.45 excluded)
    # ±2¢ ask band: [0.52, 0.54] -> 0.52*250 + 0.53*100 = 130 + 53 = 183 (0.55 excluded)
    assert snap.bid_depth_usd == pytest.approx(172.0)
    assert snap.ask_depth_usd == pytest.approx(183.0)
    assert snap.total_depth_usd == pytest.approx(355.0)


def test_price_change_add_update_remove_and_reconcile():
    ob = OrderBook("tok-yes")
    ob.apply_book_snapshot(
        bids=[{"price": "0.50", "size": "200"}, {"price": "0.49", "size": "100"}],
        asks=[{"price": "0.52", "size": "200"}, {"price": "0.54", "size": "100"}],
    )
    # Remove best bid 0.50, update ask 0.52 -> 50, add new bid 0.48
    ob.apply_price_change(price=0.50, size=0.0, side="BUY")
    ob.apply_price_change(price=0.52, size=50.0, side="SELL")
    ob.apply_price_change(price=0.48, size=300.0, side="BUY")

    assert ob.best_bid() == pytest.approx(0.49)
    assert ob.best_ask() == pytest.approx(0.52)
    assert ob.asks[0.52] == pytest.approx(50.0)
    assert ob.bids[0.48] == pytest.approx(300.0)

    # Reconcile prunes stale crossed levels
    ob.apply_price_change(price=0.55, size=10.0, side="BUY")  # stale bid above best_bid
    ob.reconcile_top_of_book(best_bid=0.49, best_ask=0.52)
    assert 0.55 not in ob.bids
    assert ob.best_bid() == pytest.approx(0.49)
