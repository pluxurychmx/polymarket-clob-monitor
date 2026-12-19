"""CLI entrypoint for the Polymarket CLOB Microstructure Monitor."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from dotenv import load_dotenv

from .alerts import AlertEngine
from .config import MonitorConfig
from .feeds import BinanceBTCFeed, PolymarketCLOBFeed, discover_btc_market
from .formatter import format_alert, format_markets_status
from .models import AlertEvent, BinanceTicker, TokenMeta
from .telegram_bot import TelegramBotClient

logger = logging.getLogger("polymarket_monitor")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="polymarket-monitor",
        description="Read-only Polymarket CLOB microstructure + Binance BTCUSDT monitor (Public Demo).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Run live feeds and alert evaluation without Telegram credentials, printing to stdout.",
    )
    p.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Optional run duration in seconds (useful for --dry-run verification).",
    )
    p.add_argument(
        "--token-ids",
        type=str,
        default=None,
        help="Comma-separated Polymarket CLOB token IDs (YES,NO). Auto-discovers active BTC market if omitted.",
    )
    p.add_argument(
        "--market-name",
        type=str,
        default=None,
        help="Optional display name when using --token-ids.",
    )
    p.add_argument(
        "--market-query",
        type=str,
        default=None,
        help="Gamma API discovery query (default: bitcoin).",
    )
    p.add_argument("--spread-cents", type=float, default=None, help="Spread alert threshold in cents (default: 3.0).")
    p.add_argument("--depth-drop-pct", type=float, default=None, help="±2¢ USD depth drop threshold %% (default: 40.0).")
    p.add_argument("--prob-move-cents", type=float, default=None, help="Probability move threshold in cents (default: 5.0).")
    p.add_argument("--cooldown-sec", type=float, default=None, help="Per-market/per-alert cooldown seconds (default: 120).")
    p.add_argument("--allow-tail", action="store_true", help="Disable tail-price guard (mid < 0.05 or > 0.95).")
    p.add_argument("--log-level", type=str, default="INFO", help="Logging level (INFO, DEBUG, WARNING).")
    return p


async def run_monitor(config: MonitorConfig) -> int:
    if not config.dry_run and not config.telegram_bot_token:
        logger.error(
            "TELEGRAM_BOT_TOKEN is required unless --dry-run is set. "
            "Run with --dry-run to test live feeds without Telegram."
        )
        return 2

    # Resolve tracked tokens (YES + NO)
    if config.token_ids:
        name = config.market_name or "Custom Polymarket Market"
        tokens = [
            TokenMeta(
                token_id=tid,
                market_name=name,
                side="YES" if i == 0 else ("NO" if i == 1 else f"OUTCOME_{i}"),
            )
            for i, tid in enumerate(config.token_ids)
        ]
    else:
        tokens = await discover_btc_market(
            gamma_api_base=config.gamma_api_base,
            query=config.market_query,
            tail_min_mid=config.thresholds.tail_min_mid,
            tail_max_mid=config.thresholds.tail_max_mid,
        )

    logger.info(
        "Tracking market: %s (%s)",
        tokens[0].market_name,
        ", ".join(f"{t.side}={t.token_id[:10]}..." for t in tokens),
    )

    btc_ticker = BinanceTicker()
    alert_engine = AlertEngine(config.thresholds)
    alerts_emitted: list[AlertEvent] = []
    tg_client: TelegramBotClient | None = None

    async def on_alert(event: AlertEvent) -> None:
        alerts_emitted.append(event)
        formatted = format_alert(event)
        print("\n" + "=" * 60)
        print(formatted)
        print("=" * 60, flush=True)
        if tg_client is not None:
            await tg_client.send_alert(event)

    pm_feed = PolymarketCLOBFeed(
        ws_url=config.polymarket_clob_ws,
        tokens=tokens,
        alert_engine=alert_engine,
        btc_ticker=btc_ticker,
        on_alert=on_alert,
    )
    bn_feed = BinanceBTCFeed(ws_urls=config.binance_ws_urls, ticker=btc_ticker)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async def _duration_timer() -> None:
        assert config.duration_sec is not None
        await asyncio.sleep(config.duration_sec)
        stop_event.set()

    tasks: list[asyncio.Task[None]] = [
        asyncio.create_task(pm_feed.run(stop_event), name="polymarket-clob-ws"),
        asyncio.create_task(bn_feed.run(stop_event), name="binance-btcusdt-ws"),
    ]
    if config.duration_sec is not None:
        tasks.append(asyncio.create_task(_duration_timer(), name="duration-timer"))

    if not config.dry_run:
        tg_client = TelegramBotClient(
            token=config.telegram_bot_token,
            default_chat_id=config.telegram_chat_id,
            thresholds=config.thresholds,
            tokens=tokens,
            get_snapshots=lambda: pm_feed.snapshots,
            btc_ticker=btc_ticker,
            pm_latency=pm_feed.latency,
            bn_latency=bn_feed.latency,
        )
        async with tg_client:
            tasks.append(asyncio.create_task(tg_client.poll_loop(stop_event), name="telegram-poll"))
            await stop_event.wait()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    else:
        await stop_event.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        # Print clean dry-run summary + latency telemetry
        print("\n--- DRY-RUN SUMMARY ---")
        print(
            format_markets_status(
                tokens=tokens,
                snapshots=pm_feed.snapshots,
                btc=btc_ticker,
                pm_latency=pm_feed.latency,
                bn_latency=bn_feed.latency,
            )
        )
        print(f"CLOB event breakdown: {pm_feed.event_counts}")
        print(f"CLOB latency stats:   {pm_feed.latency.summary()}")
        print(f"Binance latency stats:{bn_feed.latency.summary()}")
        print(f"Alerts emitted:       {len(alerts_emitted)}")

    return 0


def cli(argv: list[str] | None = None) -> None:
    load_dotenv()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    config = MonitorConfig.from_env()
    config.dry_run = args.dry_run
    config.duration_sec = args.duration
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

    sys.exit(asyncio.run(run_monitor(config)))


if __name__ == "__main__":
    cli()
