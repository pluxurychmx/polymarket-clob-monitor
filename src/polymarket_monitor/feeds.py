"""Public read-only live data feeds: Polymarket Gamma + CLOB WS and Binance BTCUSDT WS."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable

import aiohttp
import websockets

from .alerts import AlertEngine
from .models import AlertEvent, BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta
from .orderbook import OrderBook

logger = logging.getLogger(__name__)


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except json.JSONDecodeError:
            return []
    return []


async def discover_btc_market(
    gamma_api_base: str = "https://gamma-api.polymarket.com",
    query: str = "bitcoin",
    tail_min_mid: float = 0.05,
    tail_max_mid: float = 0.95,
) -> list[TokenMeta]:
    """Discover the most active liquid BTC market (YES + NO tokens) via Gamma API."""
    q_terms = {query.lower(), "btc", "bitcoin"} if query.lower() in {"btc", "bitcoin"} else {query.lower()}
    candidates: list[dict[str, Any]] = []

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        # 1) Crypto events ordered by 24h volume (fast path for active BTC markets)
        try:
            async with session.get(
                f"{gamma_api_base}/events",
                params={
                    "active": "true",
                    "closed": "false",
                    "tag_slug": "crypto",
                    "limit": "20",
                    "order": "volume24hr",
                    "ascending": "false",
                },
            ) as resp:
                if resp.status == 200:
                    events = await resp.json()
                    for ev in events:
                        ev_title = str(ev.get("title", "")).lower()
                        for m in ev.get("markets", []):
                            candidates.append((ev_title, m))
        except Exception as exc:
            logger.warning("Gamma /events lookup failed: %s", exc)

        # 2) Fallback / supplement via /markets
        if not candidates:
            async with session.get(
                f"{gamma_api_base}/markets",
                params={
                    "active": "true",
                    "closed": "false",
                    "limit": "100",
                    "order": "volume24hr",
                    "ascending": "false",
                },
            ) as resp:
                resp.raise_for_status()
                markets = await resp.json()
                for m in markets:
                    candidates.append(("", m))

    scored: list[tuple[tuple[bool, bool, float], dict[str, Any], list[str], list[str]]] = []
    seen_ids: set[str] = set()
    for ev_title, m in candidates:
        mid_id = str(m.get("id", ""))
        if mid_id in seen_ids:
            continue
        seen_ids.add(mid_id)

        if not m.get("enableOrderBook") or m.get("closed") or m.get("acceptingOrders") is False:
            continue

        question = str(m.get("question", ""))
        slug = str(m.get("slug", ""))
        haystack = f"{question} {slug} {ev_title}".lower()
        if not any(term in haystack for term in q_terms):
            continue

        token_ids = _parse_json_list(m.get("clobTokenIds"))
        if len(token_ids) < 2:
            continue
        outcomes = _parse_json_list(m.get("outcomes")) or ["YES", "NO"]

        bb = float(m.get("bestBid") or 0.0)
        ba = float(m.get("bestAsk") or 0.0)
        mid = (bb + ba) / 2.0 if (bb > 0 and ba > 0) else 0.0
        vol24h = float(m.get("volume24hr") or 0.0)

        in_non_tail = tail_min_mid <= mid <= tail_max_mid
        in_central = 0.15 <= mid <= 0.85
        scored.append(((in_non_tail, in_central, vol24h), m, token_ids, outcomes))

    if not scored:
        raise RuntimeError(f"No active orderbook-enabled Polymarket markets found for query='{query}'.")

    scored.sort(key=lambda item: item[0], reverse=True)
    _, best_market, token_ids, outcomes = scored[0]
    question = str(best_market.get("question", "Unknown Market"))
    slug = str(best_market.get("slug", ""))
    vol24h = float(best_market.get("volume24hr") or 0.0)

    sides = [
        (outcomes[i].upper() if i < len(outcomes) else ("YES" if i == 0 else "NO"))
        for i in range(2)
    ]
    return [
        TokenMeta(
            token_id=token_ids[0],
            market_name=question,
            side=sides[0],
            market_slug=slug,
            volume_24h=vol24h,
        ),
        TokenMeta(
            token_id=token_ids[1],
            market_name=question,
            side=sides[1],
            market_slug=slug,
            volume_24h=vol24h,
        ),
    ]


async def discover_short_term_btc_market(
    gamma_api_base: str = "https://gamma-api.polymarket.com",
    now: float | None = None,
    window_sec: int = 300,
    slug_prefix: str = "btc-updown-5m",
) -> tuple[list[TokenMeta], float] | None:
    """Find the currently live 5-minute BTC Up/Down market (slug btc-updown-5m-<window_start>).

    Returns (tokens, end_ts_epoch) or None if no live orderbook market is found.
    """
    now = time.time() if now is None else now
    start = int(now) - int(now) % window_sec
    # Skip the current window if it closes within 60s (book is effectively resolved).
    candidates = (start, start + window_sec) if (start + window_sec - now) > 60 else (start + window_sec,)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        for ws_start in candidates:
            slug = f"{slug_prefix}-{ws_start}"
            try:
                async with session.get(f"{gamma_api_base}/markets", params={"slug": slug}) as resp:
                    if resp.status != 200:
                        continue
                    markets = await resp.json()
            except Exception as exc:
                logger.warning("Gamma 5m lookup failed for %s: %s", slug, exc)
                continue
            for m in markets:
                if not m.get("enableOrderBook") or m.get("closed") or m.get("acceptingOrders") is False:
                    continue
                token_ids = _parse_json_list(m.get("clobTokenIds"))
                if len(token_ids) < 2:
                    continue
                outcomes = _parse_json_list(m.get("outcomes")) or ["UP", "DOWN"]
                question = str(m.get("question", slug))
                vol = float(m.get("volume24hr") or 0.0)
                tokens = [TokenMeta(token_ids[i], question, outcomes[i].upper(), slug, vol) for i in range(2)]
                return tokens, float(ws_start + window_sec)
    return None


class PolymarketCLOBFeed:
    """Connects to Polymarket public CLOB WebSocket and maintains real L2 orderbooks."""

    def __init__(
        self,
        ws_url: str,
        tokens: list[TokenMeta],
        alert_engine: AlertEngine,
        btc_ticker: BinanceTicker,
        on_alert: Callable[[AlertEvent], Awaitable[None]],
    ) -> None:
        self.ws_url = ws_url
        self.tokens = {t.token_id: t for t in tokens}
        self.books: dict[str, OrderBook] = {t.token_id: OrderBook(t.token_id) for t in tokens}
        self.snapshots: dict[str, OrderBookSnapshot] = {}
        self.alert_engine = alert_engine
        self.btc_ticker = btc_ticker
        self.on_alert = on_alert
        self.latency = LatencyStats()
        self.event_counts: dict[str, int] = {}
        self.connected: bool = False
        self.reconnects: int = 0
        self.duplicates_skipped: int = 0
        # Bounded set of recently applied price_change keys. Level updates carry absolute sizes
        # (idempotent), and every (re)connect starts with a full book snapshot, so this only
        # filters exact replays of the same update.
        self._seen_keys: set[tuple] = set()
        self._seen_order: deque[tuple] = deque(maxlen=20000)

    async def _heartbeat(self, ws: Any, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await asyncio.sleep(10.0)
            if stop_event.is_set():
                return
            try:
                await ws.send("PING")
            except Exception:
                return

    async def run(self, stop_event: asyncio.Event) -> None:
        backoff = 1.0
        token_ids = list(self.tokens.keys())

        while not stop_event.is_set():
            hb_task: asyncio.Task[None] | None = None
            try:
                logger.info("Connecting to Polymarket CLOB WS (%d tokens)...", len(token_ids))
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=10,
                    ping_timeout=10,
                    close_timeout=5,
                    max_size=4 * 1024 * 1024,
                ) as ws:
                    await ws.send(json.dumps({"assets_ids": token_ids, "type": "market"}))
                    self.connected = True
                    backoff = 1.0
                    hb_stop = asyncio.Event()
                    hb_task = asyncio.create_task(self._heartbeat(ws, hb_stop))
                    try:
                        while not stop_event.is_set():
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                            except asyncio.TimeoutError:
                                continue

                            if isinstance(raw, bytes):
                                raw = raw.decode("utf-8", errors="ignore")
                            if raw in {"PONG", "PING", ""}:
                                continue

                            recv_wall_ms = time.time() * 1000.0
                            t_proc = time.perf_counter()
                            try:
                                payload = json.loads(raw)
                            except json.JSONDecodeError:
                                continue

                            items = payload if isinstance(payload, list) else [payload]
                            for item in items:
                                if isinstance(item, dict):
                                    await self._handle_event(item, recv_wall_ms, t_proc)
                    finally:
                        hb_stop.set()
                        if hb_task is not None:
                            hb_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                if stop_event.is_set():
                    break
                self.reconnects += 1
                logger.warning("Polymarket CLOB WS disconnected (%s). Reconnecting in %.1fs...", exc, backoff)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)
            finally:
                self.connected = False

    async def _handle_event(
        self,
        event: dict[str, Any],
        recv_wall_ms: float,
        t_proc_start: float,
    ) -> None:
        et = str(event.get("event_type", "unknown"))
        self.event_counts[et] = self.event_counts.get(et, 0) + 1

        wire_ms: float | None = None
        raw_ts = event.get("timestamp")
        if raw_ts is not None:
            try:
                wire_ms = recv_wall_ms - float(raw_ts)
            except (TypeError, ValueError):
                wire_ms = None

        updated_tokens: set[str] = set()

        if et == "book":
            asset_id = str(event.get("asset_id", ""))
            book = self.books.get(asset_id)
            if book is not None:
                book.apply_book_snapshot(event.get("bids", []), event.get("asks", []))
                updated_tokens.add(asset_id)

        elif et == "price_change":
            top_by_asset: dict[str, tuple[float | None, float | None]] = {}
            for pc in event.get("price_changes", []):
                asset_id = str(pc.get("asset_id", ""))
                book = self.books.get(asset_id)
                if book is None:
                    continue
                key = (asset_id, pc.get("epoch"), pc.get("seq"), pc.get("price"), pc.get("side"), pc.get("size"))
                if pc.get("seq") is not None:
                    if key in self._seen_keys:
                        self.duplicates_skipped += 1
                        continue
                    if len(self._seen_order) == self._seen_order.maxlen:
                        self._seen_keys.discard(self._seen_order[0])
                    self._seen_order.append(key)
                    self._seen_keys.add(key)
                try:
                    price = float(pc["price"])
                    size = float(pc["size"])
                    side = str(pc.get("side", ""))
                except (KeyError, TypeError, ValueError):
                    continue
                book.apply_price_change(price=price, size=size, side=side)
                updated_tokens.add(asset_id)
                bb_raw, ba_raw = pc.get("best_bid"), pc.get("best_ask")
                if bb_raw is not None and ba_raw is not None:
                    try:
                        top_by_asset[asset_id] = (float(bb_raw), float(ba_raw))
                    except (TypeError, ValueError):
                        pass

            for asset_id, (bb, ba) in top_by_asset.items():
                self.books[asset_id].reconcile_top_of_book(bb, ba)

        else:
            # Other event types (e.g. last_trade_price) are counted for telemetry
            # but intentionally do NOT drive orderbook liquidity alerts.
            proc_ms = (time.perf_counter() - t_proc_start) * 1000.0
            self.latency.record(wire_ms=wire_ms, proc_ms=proc_ms)
            return

        now_sec = recv_wall_ms / 1000.0
        band = self.alert_engine.thresholds.depth_band_cents
        emitted: list[AlertEvent] = []

        for asset_id in updated_tokens:
            book = self.books[asset_id]
            meta = self.tokens[asset_id]
            snap = book.snapshot(band_cents=band, now=now_sec)
            self.snapshots[asset_id] = snap
            proc_ms = (time.perf_counter() - t_proc_start) * 1000.0
            emitted.extend(
                self.alert_engine.evaluate(
                    meta=meta,
                    snap=snap,
                    btc=self.btc_ticker,
                    wire_latency_ms=wire_ms,
                    proc_latency_ms=proc_ms,
                    t_recv=now_sec,
                )
            )

        total_proc_ms = (time.perf_counter() - t_proc_start) * 1000.0
        self.latency.record(wire_ms=wire_ms, proc_ms=total_proc_ms)

        for alert in emitted:
            await self.on_alert(alert)


class BinanceBTCFeed:
    """Connects to Binance public BTCUSDT trade stream with automatic endpoint fallback."""

    def __init__(
        self,
        ws_urls: tuple[str, ...],
        ticker: BinanceTicker,
    ) -> None:
        self.ws_urls = ws_urls
        self.ticker = ticker
        self.latency = LatencyStats()
        self.connected: bool = False
        self.reconnects: int = 0
        self.duplicates_skipped: int = 0
        self._last_trade_id: int | None = None

    async def run(self, stop_event: asyncio.Event) -> None:
        backoff = 1.0
        idx = 0

        while not stop_event.is_set():
            url = self.ws_urls[idx % len(self.ws_urls)]
            try:
                logger.info("Connecting to Binance BTCUSDT WS: %s", url)
                async with websockets.connect(
                    url,
                    ping_interval=15,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    self.connected = True
                    self.ticker.endpoint = url.split("/")[2]
                    backoff = 1.0
                    while not stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue

                        recv_wall_ms = time.time() * 1000.0
                        t_proc = time.perf_counter()
                        try:
                            data = json.loads(raw)
                            trade_id = int(data["t"]) if "t" in data else None
                            if trade_id is not None and self._last_trade_id is not None and trade_id <= self._last_trade_id:
                                self.duplicates_skipped += 1
                                continue
                            self._last_trade_id = trade_id
                            price = float(data["p"])
                            event_ms = int(data["E"]) if "E" in data else None
                        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                            continue

                        self.ticker.record(
                            price=price,
                            local_ts=recv_wall_ms / 1000.0,
                            event_ms=event_ms,
                        )
                        wire_ms = (recv_wall_ms - event_ms) if event_ms is not None else None
                        proc_ms = (time.perf_counter() - t_proc) * 1000.0
                        self.latency.record(wire_ms=wire_ms, proc_ms=proc_ms)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                if stop_event.is_set():
                    break
                idx += 1
                self.reconnects += 1
                logger.warning("Binance WS error on %s (%s). Switching endpoint in %.1fs...", url, exc, backoff)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)
            finally:
                self.connected = False
