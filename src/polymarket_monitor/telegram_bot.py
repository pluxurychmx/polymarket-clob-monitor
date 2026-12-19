"""Minimal async Telegram Bot API client (aiohttp) for /start, /markets, /settings and alerts."""

from __future__ import annotations

import asyncio
import time
import logging
from typing import Callable

import aiohttp

from .config import AlertThresholds
from .settings_store import save_settings
from .formatter import format_alert, format_markets_status, format_settings
from .models import AlertEvent, BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta

logger = logging.getLogger(__name__)


def parse_settings_command(text: str) -> tuple[str | None, float | None, str | None]:
    """Parse '/settings', '/settings key value', or '/settings key=value'.

    Returns (key, value, error_message).
    """
    parts = text.strip().split()
    if len(parts) <= 1:
        return None, None, None

    if len(parts) == 2 and "=" in parts[1]:
        key, raw_val = parts[1].split("=", 1)
    elif len(parts) >= 3:
        key, raw_val = parts[1], parts[2]
    else:
        return None, None, "Usage: /settings <key> <value> (e.g. /settings spread_cents 2.5)"

    try:
        return key.strip().lower(), float(raw_val.strip()), None
    except ValueError:
        return None, None, f"Invalid numeric value: '{raw_val}'"


class TelegramBotClient:
    """Handles Telegram Bot API long-polling commands and alert delivery."""

    def __init__(
        self,
        token: str,
        default_chat_id: str,
        thresholds: AlertThresholds,
        get_tokens: Callable[[], list[TokenMeta]],
        get_snapshots: Callable[[], dict[str, OrderBookSnapshot]],
        btc_ticker: BinanceTicker,
        pm_latency: LatencyStats,
        bn_latency: LatencyStats,
        get_mode_note: Callable[[], str] = lambda: "",
        persist_settings: bool = True,
    ) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.default_chat_id = default_chat_id
        self.thresholds = thresholds
        self.get_tokens = get_tokens
        self.get_mode_note = get_mode_note
        self.persist_settings = persist_settings
        self.get_snapshots = get_snapshots
        self.btc_ticker = btc_ticker
        self.pm_latency = pm_latency
        self.bn_latency = bn_latency
        self._session: aiohttp.ClientSession | None = None
        self._offset: int = 0

    async def __aenter__(self) -> "TelegramBotClient":
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def send_message(self, chat_id: str, text: str) -> bool:
        if not chat_id or self._session is None:
            return False
        try:
            async with self._session.post(
                f"{self.base_url}/sendMessage",
                json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.warning("Telegram sendMessage failed (%s): %s", resp.status, body[:200])
                    return False
                return True
        except Exception as exc:
            logger.warning("Telegram sendMessage error: %s", exc)
            return False

    async def send_alert(self, event: AlertEvent) -> float | None:
        """Send alert; returns epoch time when Telegram confirmed delivery (t_tg_sent) or None."""
        if not self.default_chat_id:
            return None
        ok = await self.send_message(self.default_chat_id, format_alert(event))
        return time.time() if ok else None

    def handle_command(self, text: str) -> str | None:
        """Pure command router (unit-testable without network)."""
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None

        cmd = stripped.split()[0].split("@")[0].lower()

        if cmd == "/start":
            market_names = sorted({t.market_name for t in self.get_tokens()})
            tracked = ", ".join(market_names) if market_names else "none"
            return (
                "Polymarket CLOB Microstructure Monitor (Public Demo)\n"
                f"Tracking: {tracked}\n"
                "Mode: Read-only public feeds (Polymarket CLOB WS + Binance BTCUSDT WS)\n\n"
                "Commands:\n"
                "/markets - live bid/ask, spread, ±2¢ depth & BTCUSDT\n"
                "/settings - view or update alert thresholds\n"
                "/mode - market selection mode & tracked market"
            )

        if cmd == "/markets":
            return format_markets_status(
                tokens=self.get_tokens(),
                snapshots=self.get_snapshots(),
                btc=self.btc_ticker,
                pm_latency=self.pm_latency,
                bn_latency=self.bn_latency,
                mode_note=self.get_mode_note(),
            )

        if cmd == "/mode":
            return self.get_mode_note() or "Mode info unavailable"

        if cmd == "/settings":
            key, value, err = parse_settings_command(stripped)
            if err:
                return err
            if key is None or value is None:
                return format_settings(self.thresholds)
            ok, msg = self.thresholds.update_setting(key, value)
            if ok and self.persist_settings:
                save_settings(self.thresholds)
            prefix = "OK: " if ok else "Error: "
            return f"{prefix}{msg}\n\n{format_settings(self.thresholds)}"

        return "Unknown command. Available: /start, /markets, /settings, /mode"

    async def poll_loop(self, stop_event: asyncio.Event) -> None:
        """Long-poll Telegram getUpdates until stop_event is set."""
        assert self._session is not None
        while not stop_event.is_set():
            try:
                async with self._session.get(
                    f"{self.base_url}/getUpdates",
                    params={"timeout": 15, "offset": self._offset},
                ) as resp:
                    if resp.status != 200:
                        await asyncio.sleep(3.0)
                        continue
                    data = await resp.json()
                    for upd in data.get("result", []):
                        self._offset = max(self._offset, int(upd["update_id"]) + 1)
                        msg = upd.get("message") or {}
                        text = msg.get("text")
                        chat = msg.get("chat") or {}
                        chat_id = str(chat.get("id", ""))
                        if not text or not chat_id:
                            continue
                        if not self.default_chat_id:
                            self.default_chat_id = chat_id
                        reply = self.handle_command(text)
                        if reply:
                            await self.send_message(chat_id, reply)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telegram poll error: %s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
