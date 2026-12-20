# Polymarket CLOB Microstructure Monitor (Public Demo)

A lightweight, **read-only** external monitoring layer for Polymarket CLOB orderbook microstructure paired with live Binance `BTCUSDT` spot context and Telegram alerting.

![Polymarket CLOB Monitor Demo](assets/demo.gif)

*`/start` live snapshot and `/status` captured 2026-12-20 11:43:52 UTC; the liquidity drop alert is a real event logged by the demo bot at 2026-12-20 11:42:03.757 UTC.*

## Who is this for?

- **Polymarket market makers** watching whether their resting quotes sit in a thinning book
- **5m BTC Up/Down scalpers** who care about spread and near-touch depth, not just the last price
- **Quant developers** who want a small, readable reference for CLOB L2 reconstruction and microstructure alerts
- **Trading teams** that monitor order-book liquidity across markets and want alerts delivered to Telegram

## What it monitors

- **Spread** in absolute cents (`best_ask - best_bid`)
- **Observed BID depth** and **observed ASK depth**, separately, within `±2¢` of the best price
- **Sharp probability moves** (mid-price shift within a rolling 60 s window)
- **Binance `BTCUSDT` spot** price and 60 s change as context
- On the **auto-rotating 5-minute BTC Up/Down markets** (rolls to the next window every 5 min)

## What problem it solves

A standalone **monitoring layer for traders and market-maker bot operators** — not another trading bot. It watches the book from the outside and flags **thin books, widening spreads, stale/pulled quotes and one-sided liquidity drops** before resting quotes get picked off, and delivers them to Telegram with timestamps. It never places orders and needs no trading keys or wallet access.

## Try it in 10 seconds

1. Open **[@PolymarketClobDemoBot](https://t.me/PolymarketClobDemoBot)** in Telegram.
2. Send `/start` — you are subscribed and immediately get the current live 5m market, time left in the window, a live snapshot (mid, bid/ask, spread, BID/ASK ±2¢ depth, BTCUSDT) and the list of alerts.
3. `/status` — live snapshot on demand.
4. `/samples` — `[SAMPLE]` examples of every alert type, in the exact real alert layout, without waiting for volatility.
5. `/settings` — view the alert thresholds. `/stop` — pause alerts for your chat.

Multiple users can subscribe at the same time; each chat has its own subscription.

```text
Polymarket CLOB Microstructure Monitor (Public Demo)
You are subscribed to live alerts. Read-only public feeds, no keys.

Monitoring now: Bitcoin Up or Down - December 20, 6:05AM-6:10AM ET [btc-updown-5m-1797764700]
Window closes in: 2m 05s
...
Live snapshot:
- UP: mid 0.525 | bid 0.520 / ask 0.530 | spread 1.00¢
  Bid depth (±2¢): $2,400.00 | Ask depth (±2¢): $1,800.00
- DOWN: mid 0.475 | bid 0.470 / ask 0.480 | spread 1.00¢
  Bid depth (±2¢): $1,800.00 | Ask depth (±2¢): $2,400.00
Binance BTCUSDT: $46,500.00 (+0.01% 60s)

3 alerts: spread widening (>= 3¢) | BID or ASK observed ±2¢ depth drop (>= 40% vs rolling baseline) | sharp probability move (>= 5¢ mid in 60s).
...
```
*(illustrative values)*

---

## Architecture

```mermaid
flowchart LR
    G[Polymarket Gamma API<br/>Active BTC Market Discovery] --> M[Monitor Runtime]
    PM[Polymarket CLOB WS<br/>book + price_change] --> OB[In-Memory L2 OrderBook<br/>UP & DOWN bids/asks]
    BN[Binance BTCUSDT WS<br/>data-stream.binance.vision<br/>fallback: stream.binance.com:443] --> TK[Spot Context<br/>Price + 60s % Change]
    OB --> AE[Alert Engine<br/>Spread / ±2¢ Depth / Prob Move<br/>Cooldown & Tail-Price Guard]
    TK --> AE
    AE --> TG[Telegram Bot API<br/>subscribers: /start, /status, /samples, /settings, /stop + Alerts]
    AE --> DR[Stdout --dry-run Mode]
```

---

## The 3 Alerts

1. **Spread Alert (absolute cents + tail-price guard)** — fires when `best_ask - best_bid` reaches a threshold in cents (default 3.0¢). Markets with mid < 0.05 or > 0.95 are ignored unless `--allow-tail`.
2. **Liquidity Drop Alert (observed ±2¢ bid/ask depth)** — the in-memory L2 book (from `book` snapshots + `price_change` deltas) gives the USD notional resting within ±2¢ of best bid and, separately, within ±2¢ of best ask. Each side is compared with its own rolling median baseline; an alert fires when either side drops ≥ 40% from a baseline ≥ $100. This is *observed resting depth*, not guaranteed fill size (orders can be cancelled before you reach them). `last_trade_price` events never drive this alert.
3. **Probability Movement Alert** — mid-price shift ≥ 5.0¢ within a rolling 60 s window.

Per-token, per-alert-type cooldown (default 120 s) prevents spam.

## Market Selection (`--market-mode`)

| Mode | Behaviour |
|---|---|
| `auto` (default) | Prefer the live **5-minute BTC Up/Down** market (Gamma slug `btc-updown-5m-<window_start>`), skipping a window that closes within 60 s, and roll over automatically every 5 min. Falls back to the most liquid mid-range BTC market if none is live. |
| `5m` | Only 5-minute BTC markets (error if none). |
| `liquid` | Most liquid mid-range BTC market via Gamma `/events` / `/markets`. |

Explicit `--token-ids UP,DOWN` overrides discovery. Telegram `/mode` and `/status` show which market is tracked.

## Sample Alert Output

```text
[PROBABILITY SHIFT] Bitcoin Up or Down - December 19, 6:30PM-6:35PM ET (UP)
Reason: Mid moved -6.00¢ in ≤60s (0.595 → 0.535, threshold 5¢)
Top of Book: bid 0.530 / ask 0.540 | spread 1.00¢
Bid depth (±2¢): $3,214.68 -> $1,303.39 (-59.5%)
Ask depth (±2¢): $3,650.73 -> $1,551.58 (-57.5%)
Last book update: 2026-12-19 23:30:18.296 UTC
Binance BTCUSDT: $47,119.86 (+0.00% 60s)
Latency: wire 51.1ms (raw, incl. clock offset) | local proc 0.722ms
t_recv 23:30:18.296 UTC | t_proc_done 23:30:18.297 UTC | t_tg_sent ... | recv->send ...ms
```

Every alert also logs one `TIMESTAMPS` line with `t_recv` (WS frame received), `t_proc_done` (book + alert evaluation done) and `t_tg_sent` (Telegram API confirmed delivery), plus the local recv→send overhead in ms.

## Measured Telemetry (15 s `--dry-run`, auto mode, 5m BTC market)

| Metric | Polymarket CLOB WS (UP + DOWN) | Binance BTCUSDT WS |
|---|---|---|
| Events | 7,351 (book 118, price_change 7,157, last_trade_price 76) | 187 trades |
| Local processing (monotonic) | 1.36 ms median / 1.40 ms p90 | < 0.01 ms median |
| Raw `local_wall − exchange_ts` | 284 ms median / 318 ms p90 | 83 ms median / 91 ms p90 |
| Reconnects / duplicate updates skipped | 0 / 0 | 0 / 0 |

**Honest latency notes.** Raw wire figures mix network transit with the clock offset between this host and the exchange (in earlier runs the CLOB delta was even negative, i.e. the host clock lagged), and they grow during bursts such as the opening seconds of a 5-minute window. They are *not* a precise one-way latency. The monotonic local-processing number is the reliable part: parsing, L2 update and alert evaluation take ~1 ms. This is a monitoring tool, not a low-latency execution system; network position (host region, VPS near the exchange) dominates end-to-end timing.

## Reconnect & Safety

- CLOB WS: exponential backoff (1 s → 30 s), `PING` heartbeat every 10 s, fresh `book` snapshot on every (re)connect replaces local state; exact replays of a `price_change` are skipped.
- Binance WS: `data-stream.binance.vision` → fallback `stream.binance.com:443` (port 9443 is avoided, it returns HTTP 451 in some regions).
- `/settings` thresholds and the set of subscribed Telegram chats are persisted to a gitignored `.runtime_settings.json` and reloaded on restart (`--no-persist` to disable).
- Subscriptions: `/start` adds the chat, `/stop` removes it; chats that block the bot are removed automatically. `/start` events are logged as `DEMO_START` with a short hash of the chat id (no raw ids, no token).
- If `TELEGRAM_CHAT_ID` (owner) is set, only that chat can change thresholds; otherwise anyone in the public demo can tune them.

## Quick Start

```bash
git clone https://github.com/pluxurychmx/polymarket-clob-monitor.git
cd polymarket-clob-monitor
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Live, no Telegram, no keys
PYTHONPATH=src python -m polymarket_monitor.main --dry-run --duration 20 --market-mode auto

# With Telegram (set TELEGRAM_BOT_TOKEN, optionally TELEGRAM_CHAT_ID, in .env)
cp .env.example .env
PYTHONPATH=src python -m polymarket_monitor.main --market-mode auto

pytest -v
```

Telegram commands: `/start`, `/status` (alias `/markets`), `/samples`, `/settings [key value]`, `/stop`, `/mode`.

## Scope & Limitations (Public Demo vs. Private Core)

This repository is intentionally scoped as a clean **Public Demo**:
- **Included:** Public read-only Polymarket Gamma/CLOB WS + Binance BTCUSDT WS, real L2 orderbook reconstruction, 3 core microstructure alerts, cooldown/dedup, multi-user Telegram interface, unit tests, `--dry-run` verification.
- **Not included (reserved for custom team deployments):** Multi-market fleet orchestration (50–500+ markets), historical depth/spread persistence (ClickHouse/TimescaleDB), cross-venue / CEX lead-lag divergence scoring, custom MM inventory/quote-skew risk hooks, webhook/Slack/PagerDuty routing, and private authenticated endpoints.
- **Security:** Zero trading keys, zero wallet access, zero order placement. Strictly read-only public market data.
- **Depth caveat:** observed ±2¢ depth is resting liquidity seen in the public book at that moment; it is not guaranteed executable volume.
- **Latency caveat:** raw wire deltas include host/exchange clock offset; only the local monotonic processing time is a clean measurement.

---

## Private Setup Options

| Option | What you get |
|---|---|
| **Basic Private Pilot ($80–$100)** | Dedicated bot, up to 3 markets, 3 custom alert thresholds, Binance BTCUSDT context, 1 tuning pass, 48 h pilot. |
| **Custom Setup ($200–$400)** | Multiple markets / data sources, private channel, integration with your existing stack (WebSocket / API). |

Looking for 2–3 Polymarket teams to test private CLOB monitoring setups.

To discuss a private setup, message the demo bot's owner via the contact you received the demo from.

---

## License

MIT
