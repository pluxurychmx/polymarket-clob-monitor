"""Minimal async Telegram Bot API client (aiohttp): multi-user subscriptions, commands and alerts."""

from __future__ import annotations

import asyncio
import hashlib
import time
import logging
from pathlib import Path
from typing import Callable

import aiohttp

from .config import AlertThresholds
from .settings_store import DEFAULT_PATH, load_subscribers, save_settings, save_subscribers
from .formatter import (
    format_alert,
    format_markets_status,
    format_onboarding,
    format_samples,
    format_settings,
)
from .models import AlertEvent, BinanceTicker, LatencyStats, OrderBookSnapshot, TokenMeta

logger = logging.getLogger(__name__)

MAX_REPLY_CHARS = 4000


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


def chat_hash(chat_id: str) -> str:
    """Short non-reversible identifier for logs (never log raw chat ids or tokens)."""
    return hashlib.sha256(f"pm-demo:{chat_id}".encode("utf-8")).hexdigest()[:10]


class TelegramBotClient:
    """Handles Telegram Bot API long-polling commands and alert delivery to all subscribers."""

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
        get_market_end_ts: Callable[[], float | None] = lambda: None,
        settings_path: Path = DEFAULT_PATH,
        admin_chat_ids: set[str] | None = None,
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
        self.get_market_end_ts = get_market_end_ts
        self.settings_path = settings_path
        self.admin_chat_ids: set[str] = set(admin_chat_ids or set())
        if default_chat_id:
            self.admin_chat_ids.add(default_chat_id)
        self.subscribers: set[str] = set()
        self.seen_users: set[str] = set()
        if persist_settings:
            self.subscribers, self.seen_users = load_subscribers(settings_path)
        if default_chat_id:
            self.subscribers.add(default_chat_id)
            self.seen_users.add(default_chat_id)
        self._session: aiohttp.ClientSession | None = None
        self._offset: int = 0

    async def __aenter__(self) -> "TelegramBotClient":
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _persist_subscribers(self) -> None:
        if self.persist_settings:
            save_subscribers(self.subscribers, self.seen_users, self.settings_path)

    async def send_message(self, chat_id: str, text: str) -> bool:
        if not chat_id or self._session is None:
            return False
        if len(text) > MAX_REPLY_CHARS:
            text = text[: MAX_REPLY_CHARS - 20] + "\n... (truncated)"
        try:
            async with self._session.post(
                f"{self.base_url}/sendMessage",
                json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.warning("Telegram sendMessage failed (%s): %s", resp.status, body[:200])
                    if resp.status == 403 and chat_id in self.subscribers:
                        # User blocked the bot: drop the subscription.
                        self.subscribers.discard(chat_id)
                        self._persist_subscribers()
                        logger.info("DEMO_UNSUBSCRIBE user=%s reason=blocked active_subscribers=%d",
                                    chat_hash(chat_id), len(self.subscribers))
                    return False
                return True
        except Exception as exc:
            logger.warning("Telegram sendMessage error: %s", exc)
            return False

    async def send_alert(self, event: AlertEvent) -> float | None:
        """Broadcast alert to every subscriber; returns epoch of first confirmed delivery or None."""
        recipients = sorted(self.subscribers)
        if not recipients:
            return None
        text = format_alert(event)
        results = await asyncio.gather(*(self.send_message(cid, text) for cid in recipients))
        return time.time() if any(results) else None

    def _settings_locked_for(self, chat_id: str) -> bool:
        """Threshold writes are owner-only when an owner chat (TELEGRAM_CHAT_ID) is configured."""
        return bool(self.admin_chat_ids) and bool(chat_id) and chat_id not in self.admin_chat_ids

    def _snapshot_text(self) -> str:
        return format_markets_status(
            tokens=self.get_tokens(),
            snapshots=self.get_snapshots(),
            btc=self.btc_ticker,
            pm_latency=self.pm_latency,
            bn_latency=self.bn_latency,
            mode_note=self.get_mode_note(),
            end_ts=self.get_market_end_ts(),
        )

    def handle_command(self, text: str, chat_id: str = "") -> str | None:
        """Command router (unit-testable without network). Updates subscriptions for /start and /stop."""
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None

        cmd = stripped.split()[0].split("@")[0].lower()

        if cmd == "/start":
            if chat_id:
                first_time = chat_id not in self.seen_users
                already = chat_id in self.subscribers
                self.subscribers.add(chat_id)
                self.seen_users.add(chat_id)
                self._persist_subscribers()
                logger.info(
                    "DEMO_START user=%s first_time=%s already_subscribed=%s unique_users_seen=%d active_subscribers=%d",
                    chat_hash(chat_id), str(first_time).lower(), str(already).lower(),
                    len(self.seen_users), len(self.subscribers),
                )
            return format_onboarding(
                tokens=self.get_tokens(),
                snapshots=self.get_snapshots(),
                btc=self.btc_ticker,
                thresholds=self.thresholds,
                mode_note=self.get_mode_note(),
                end_ts=self.get_market_end_ts(),
            )

        if cmd == "/stop":
            if chat_id and chat_id in self.subscribers:
                self.subscribers.discard(chat_id)
                self._persist_subscribers()
                logger.info("DEMO_STOP user=%s active_subscribers=%d", chat_hash(chat_id), len(self.subscribers))
                return "Alerts paused for this chat. Send /start to subscribe again (/status and /samples still work)."
            return "You are not subscribed to alerts. Send /start to subscribe."

        if cmd in ("/status", "/markets"):
            return self._snapshot_text()

        if cmd == "/samples":
            if chat_id:
                logger.info("DEMO_SAMPLES user=%s", chat_hash(chat_id))
            return format_samples(self.thresholds)

        if cmd == "/mode":
            return self.get_mode_note() or "Mode info unavailable"

        if cmd == "/settings":
            key, value, err = parse_settings_command(stripped)
            if err:
                return err
            if key is None or value is None:
                out = format_settings(self.thresholds)
                if self._settings_locked_for(chat_id):
                    out += "\n\nNote: this public demo shares one global configuration; threshold changes are reserved for the owner."
                return out
            if self._settings_locked_for(chat_id):
                return (
                    "This public demo shares one global configuration, so changing thresholds is reserved for the owner.\n"
                    "For a private setup with your own markets and thresholds, just reply here.\n\n"
                    + format_settings(self.thresholds)
                )
            ok, msg = self.thresholds.update_setting(key, value)
            if ok and self.persist_settings:
                save_settings(self.thresholds, self.settings_path)
            prefix = "OK: " if ok else "Error: "
            return f"{prefix}{msg}\n\n{format_settings(self.thresholds)}"

        return "Unknown command. Available: /start, /status, /samples, /settings, /stop, /markets, /mode"

    async def poll_loop(self, stop_event: asyncio.Event) -> None:
        """Long-poll Telegram getUpdates until stop_event is set."""
        assert self._session is not None
        logger.info("Telegram polling started: active_subscribers=%d unique_users_seen=%d",
                    len(self.subscribers), len(self.seen_users))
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
                        reply = self.handle_command(text, chat_id)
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
