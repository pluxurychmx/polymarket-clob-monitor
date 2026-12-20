"""CLI entrypoint for the Polymarket CLOB Microstructure Monitor."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time

from dotenv import load_dotenv

from .alerts import AlertEngine
from .config import MonitorConfig
from .feeds import BinanceBTCFeed, PolymarketCLOBFeed, discover_btc_market, discover_short_term_btc_market
from .formatter import format_alert, format_markets_status, format_timestamps_log
from .models import AlertEvent, BinanceTicker, LatencyStats, TokenMeta
from .settings_store import load_settings
from .telegram_bot import TelegramBotClient

logger = logging.getLogger("polymarket_monitor")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="polymarket-monitor",
        description="Read-only Polymarket CLOB microstructure + Binance BTCUSDT monitor (Public Demo).",
    )
    p.add_argument("--dry-run", action="store_true", help="Run live feeds without Telegram, printing alerts to stdout.")
    p.add_argument("--duration", type=float, default=None, help="Optional run duration in seconds.")
    p.add_argument(
        "--market-mode",
        choices=["auto", "5m", "liquid"],
        default="auto",
        help="auto: prefer live 5m BTC Up/Down market, else most liquid mid-range BTC market; "
        "5m: only 5m BTC markets (auto-rollover); liquid: most liquid mid-range BTC market.",
    )
    p.add_argument("--token-ids", type=str, default=None, help="Comma-separated CLOB token IDs (YES,NO). Overrides discovery.")
    p.add_argument("--market-name", type=str, default=None, help="Display name when using --token-ids.")
    p.add_argument("--market-query", type=str, default=None, help="Gamma discovery query for liquid mode (default: bitcoin).")
    p.add_argument("--spread-cents", type=float, default=None, help="Spread alert threshold in cents (default: 3.0).")
    p.add_argument("--depth-drop-pct", type=float, default=None, help="Per-side ±2¢ depth drop threshold %% (default: 40).")
    p.add_argument("--prob-move-cents", type=float, default=None, help="Probability move threshold in cents (default: 5.0).")
    p.add_argument("--cooldown-sec", type=float, default=None, help="Per-token/per-alert cooldown seconds (default: 120).")
    p.add_argument("--allow-tail", action="store_true", help="Disable tail-price guard (mid < 0.05 or > 0.95).")
    p.add_argument("--no-persist", action="store_true", help="Do not load/save .runtime_settings.json.")
    p.add_argument("--log-level", type=str, default="INFO")
    return p


async def select_market(config: MonitorConfig, mode: str) -> tuple[list[TokenMeta], float | None, str]:
    """Return (tokens, end_ts or None, human-readable selection note)."""
    if config.token_ids:
        name = config.market_name or "Custom Polymarket Market"
        tokens = [TokenMeta(tid, name, "YES" if i == 0 else "NO") for i, tid in enumerate(config.token_ids)]
        return tokens, None, "mode=manual (token IDs from config)"

    if mode in ("auto", "5m"):
        found = await discover_short_term_btc_market(config.gamma_api_base)
        if found is not None:
            tokens, end_ts = found
            return tokens, end_ts, f"mode={mode} -> live 5m BTC Up/Down market ({tokens[0].market_slug}), auto-rollover"
        if mode == "5m":
            raise RuntimeError("No live 5m BTC market with an orderbook found on Gamma API.")
        logger.info("No live 5m BTC market found; falling back to most liquid mid-range BTC market.")

    tokens = await discover_btc_market(
        gamma_api_base=config.gamma_api_base,
        query=config.market_query,
        tail_min_mid=config.thresholds.tail_min_mid,
        tail_max_mid=config.thresholds.tail_max_mid,
    )
    note = "mode=liquid" if mode == "liquid" else "mode=auto -> fallback: most liquid mid-range BTC market"
    return tokens, None, note


async def run_monitor(config: MonitorConfig, mode: str = "auto") -> int:
    if not config.dry_run and not config.telegram_bot_token:
        logger.error("TELEGRAM_BOT_TOKEN is required unless --dry-run is set.")
        return 2

    btc_ticker = BinanceTicker()
    alert_engine = AlertEngine(config.thresholds)
    alerts_emitted: list[AlertEvent] = []
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    state: dict = {"tokens": [], "note": "", "feed": None, "end_ts": None}
    tg_client: TelegramBotClient | None = None
    pm_latency = LatencyStats()  # shared across market rollovers

    async def on_alert(event: AlertEvent) -> None:
        alerts_emitted.append(event)
        t_tg_sent = await tg_client.send_alert(event) if tg_client is not None else None
        print("\n" + "=" * 60)
        print(format_alert(event, t_tg_sent=t_tg_sent))
        print("=" * 60, flush=True)
        logger.info(format_timestamps_log(event, t_tg_sent))

    bn_feed = BinanceBTCFeed(ws_urls=config.binance_ws_urls, ticker=btc_ticker)
    bg_tasks: list[asyncio.Task] = [asyncio.create_task(bn_feed.run(stop_event), name="binance-ws")]

    if config.duration_sec is not None:
        async def _timer() -> None:
            await asyncio.sleep(config.duration_sec)
            stop_event.set()
        bg_tasks.append(asyncio.create_task(_timer(), name="duration-timer"))

    if not config.dry_run:
        tg_client = TelegramBotClient(
            token=config.telegram_bot_token,
            default_chat_id=config.telegram_chat_id,
            thresholds=config.thresholds,
            get_tokens=lambda: state["tokens"],
            get_snapshots=lambda: state["feed"].snapshots if state["feed"] else {},
            btc_ticker=btc_ticker,
            pm_latency=pm_latency,
            bn_latency=bn_feed.latency,
            get_mode_note=lambda: state["note"],
            persist_settings=config.persist_settings,
            get_market_end_ts=lambda: state["end_ts"],
        )
        await tg_client.__aenter__()
        bg_tasks.append(asyncio.create_task(tg_client.poll_loop(stop_event), name="telegram-poll"))

    event_totals: dict[str, int] = {}
    pm_reconnects = pm_dupes = 0
    last_feed: PolymarketCLOBFeed | None = None
    try:
        while not stop_event.is_set():
            try:
                tokens, end_ts, note = await select_market(config, mode)
            except Exception as exc:
                logger.warning("Market selection failed (%s); retrying in 10s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=10)
                except asyncio.TimeoutError:
                    pass
                continue

            state["tokens"], state["note"], state["end_ts"] = tokens, note, end_ts
            logger.info("Tracking: %s | %s | %s", tokens[0].market_name, note,
                        ", ".join(f"{t.side}={t.token_id[:10]}..." for t in tokens))
            for t in tokens:
                alert_engine.reset_token(t.token_id)

            feed = PolymarketCLOBFeed(config.polymarket_clob_ws, tokens, alert_engine, btc_ticker, on_alert)
            feed.latency = pm_latency
            state["feed"] = last_feed = feed
            session_stop = asyncio.Event()

            async def _relay() -> None:
                await stop_event.wait()
                session_stop.set()

            relay = asyncio.create_task(_relay())
            feed_task = asyncio.create_task(feed.run(session_stop), name="polymarket-clob-ws")
            if end_ts is not None:
                wait_for = max(5.0, end_ts - time.time() + 2.0)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=wait_for)
                except asyncio.TimeoutError:
                    logger.info("5m market window ended; rolling over to the next market.")
            else:
                await stop_event.wait()
            session_stop.set()
            relay.cancel()
            await asyncio.gather(feed_task, relay, return_exceptions=True)
            for k, v in feed.event_counts.items():
                event_totals[k] = event_totals.get(k, 0) + v
            pm_reconnects += feed.reconnects
            pm_dupes += feed.duplicates_skipped
    finally:
        stop_event.set()
        for t in bg_tasks:
            t.cancel()
        await asyncio.gather(*bg_tasks, return_exceptions=True)
        if tg_client is not None:
            await tg_client.__aexit__()

    if config.dry_run:
        print("\n--- DRY-RUN SUMMARY ---")
        print(format_markets_status(state["tokens"], last_feed.snapshots if last_feed else {},
                                    btc_ticker, pm_latency, bn_feed.latency, mode_note=state["note"]))
        print(f"CLOB event breakdown: {event_totals}")
        print(f"CLOB latency stats:   {pm_latency.summary()}")
        print(f"Binance latency stats:{bn_feed.latency.summary()} (endpoint {btc_ticker.endpoint})")
        print(f"Reconnects: CLOB {pm_reconnects}, Binance {bn_feed.reconnects} | "
              f"duplicates skipped: CLOB {pm_dupes}, Binance {bn_feed.duplicates_skipped}")
        print(f"Alerts emitted:       {len(alerts_emitted)}")
    return 0


def cli(argv: list[str] | None = None) -> None:
    load_dotenv()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # Never log full request URLs (they would contain the bot token).
    logging.getLogger("aiohttp").setLevel(logging.WARNING)

    config = MonitorConfig.from_env()
    config.dry_run = args.dry_run
    config.duration_sec = args.duration
    config.persist_settings = not args.no_persist
    if config.persist_settings:
        load_settings(config.thresholds)
    if args.token_ids:
        config.token_ids = [t.strip() for t in args.token_ids.split(",") if t.strip()]
    if args.market_name:
        config.market_name = args.market_name
    if args.market_query:
        config.market_query = args.market_query
    if args.spread_cents is not None:
        config.thresholds.spread_cents = args.spread_cents
    if args.depth_drop_pct is not None:
        config.thresholds.depth_drop_pct = args.depth_drop_pct
    if args.prob_move_cents is not None:
        config.thresholds.prob_move_cents = args.prob_move_cents
    if args.cooldown_sec is not None:
        config.thresholds.cooldown_sec = args.cooldown_sec
    if args.allow_tail:
        config.thresholds.allow_tail_markets = True

    sys.exit(asyncio.run(run_monitor(config, mode=args.market_mode)))


if __name__ == "__main__":
    cli()
