"""In-memory Level-2 orderbook for Polymarket CLOB tokens."""

from __future__ import annotations

import time
from typing import Any, Iterable

from .models import OrderBookSnapshot


class OrderBook:
    """Maintains real bid/ask price -> size dictionaries for a single CLOB token."""

    def __init__(self, token_id: str) -> None:
        self.token_id = token_id
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.update_count: int = 0

    def apply_book_snapshot(
        self,
        bids: Iterable[dict[str, Any]],
        asks: Iterable[dict[str, Any]],
    ) -> None:
        """Replace full orderbook from a CLOB 'book' snapshot event."""
        new_bids: dict[float, float] = {}
        for level in bids:
            price = float(level["price"])
            size = float(level["size"])
            if size > 0 and 0.0 < price < 1.0:
                new_bids[price] = size

        new_asks: dict[float, float] = {}
        for level in asks:
            price = float(level["price"])
            size = float(level["size"])
            if size > 0 and 0.0 < price < 1.0:
                new_asks[price] = size

        self.bids = new_bids
        self.asks = new_asks
        self.update_count += 1

    def apply_price_change(self, price: float, size: float, side: str) -> None:
        """Apply one incremental level update from a CLOB 'price_change' event."""
        side_norm = side.upper()
        book = self.bids if side_norm in {"BUY", "BID"} else self.asks
        if size <= 0:
            book.pop(price, None)
        else:
            book[price] = size
        self.update_count += 1

    def reconcile_top_of_book(
        self,
        best_bid: float | None,
        best_ask: float | None,
    ) -> None:
        """Prune stale crossed levels if exchange top-of-book metadata is present."""
        if best_bid is None or best_ask is None or best_bid >= best_ask:
            return
        stale_bids = [p for p in self.bids if p > best_bid + 1e-9]
        for p in stale_bids:
            self.bids.pop(p, None)
        stale_asks = [p for p in self.asks if p < best_ask - 1e-9]
        for p in stale_asks:
            self.asks.pop(p, None)

    def best_bid(self) -> float | None:
        return max(self.bids) if self.bids else None

    def best_ask(self) -> float | None:
        return min(self.asks) if self.asks else None

    def depth_within_band_usd(self, band_cents: float = 2.0) -> tuple[float, float]:
        """Compute executable USD depth within ±band_cents of best bid and best ask.

        Bid depth sums price * size for all bids in [best_bid - band, best_bid].
        Ask depth sums price * size for all asks in [best_ask, best_ask + band].
        """
        band = band_cents / 100.0
        bb = self.best_bid()
        ba = self.best_ask()

        bid_usd = 0.0
        if bb is not None:
            floor_price = bb - band - 1e-9
            bid_usd = sum(p * sz for p, sz in self.bids.items() if p >= floor_price)

        ask_usd = 0.0
        if ba is not None:
            ceil_price = ba + band + 1e-9
            ask_usd = sum(p * sz for p, sz in self.asks.items() if p <= ceil_price)

        return bid_usd, ask_usd

    def snapshot(self, band_cents: float = 2.0, now: float | None = None) -> OrderBookSnapshot:
        """Build a point-in-time OrderBookSnapshot."""
        ts = now if now is not None else time.time()
        bb = self.best_bid()
        ba = self.best_ask()
        if bb is not None and ba is not None:
            spread_cents: float | None = round((ba - bb) * 100.0, 4)
            mid_price: float | None = (bb + ba) / 2.0
        else:
            spread_cents = None
            mid_price = None

        bid_usd, ask_usd = self.depth_within_band_usd(band_cents=band_cents)
        return OrderBookSnapshot(
            token_id=self.token_id,
            best_bid=bb,
            best_ask=ba,
            spread_cents=spread_cents,
            mid_price=mid_price,
            bid_depth_usd=round(bid_usd, 2),
            ask_depth_usd=round(ask_usd, 2),
            total_depth_usd=round(bid_usd + ask_usd, 2),
            band_cents=band_cents,
            bid_levels=len(self.bids),
            ask_levels=len(self.asks),
            timestamp=ts,
        )
