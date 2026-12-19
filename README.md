# Polymarket CLOB Microstructure Monitor (Public Demo)

A lightweight, **read-only** external monitoring layer for Polymarket CLOB orderbook microstructure paired with live Binance `BTCUSDT` spot context and Telegram alerting.

Built as a focused public reference implementation demonstrating how trading teams and market makers can monitor **real executable orderbook state** (absolute spreads in cents, executable USD depth within `±2¢`, and rolling mid-price shifts) without trading keys, wallet access, or polling-only dashboards.

---

## Architecture

```mermaid
flowchart LR
    G[Polymarket Gamma API<br/>Active BTC Market Discovery] --> M[Monitor Runtime]
    PM[Polymarket CLOB WS<br/>book + price_change] --> OB[In-Memory L2 OrderBook<br/>YES & NO bids/asks]
    BN[Binance BTCUSDT WS<br/>data-stream.binance.vision<br/>fallback: stream.binance.com:443] --> TK[Spot Context<br/>Price + 60s % Change]
    OB --> AE[Alert Engine<br/>Spread / ±2¢ Depth / Prob Move<br/>Cooldown & Tail-Price Guard]
    TK --> AE
    AE --> TG[Telegram Bot API<br/>/start, /markets, /settings + Alerts]
    AE --> DR[Stdout --dry-run Mode]
```

---

## What It Monitors (3 Verified Alerts)

1. **Spread Alert (Absolute Cents + Tail-Price Guard)**
   - Triggers when `best_ask - best_bid` reaches or exceeds a configurable threshold in **absolute cents** (default `3.0¢`).
   - Includes a **tail-price guard** (`mid < 0.05` or `mid > 0.95` ignored by default) because percentage spreads on 1¢–2¢ contracts produce constant false positives.
2. **Liquidity Drop Alert (Real Executable `±2¢` USD Depth)**
   - Maintains an in-memory Level-2 orderbook (`price -> size`) per outcome token from `book` snapshots and incremental `price_change` deltas.
   - Computes executable USD depth (`sum(price * size)`) strictly within `±2¢` of `best_bid` / `best_ask` — **never** driven by `last_trade_price` noise.
   - Triggers when depth drops by `>= 40%` (configurable) below the rolling median baseline (requiring a meaningful minimum baseline, default `>= $100`).
3. **Probability Movement Alert**
   - Tracks a rolling mid-price window (default `60s`) and alerts on shifts `>= 5.0¢` (configurable).

All alerts enforce **per-token, per-alert-type cooldown & deduplication** so rapid orderbook churn does not spam Telegram.

---

## Sample Alert Output

```text
[SPREAD ALERT] Will Bitcoin dip to $40,000 by December 31, 2026? (YES)
Reason: Spread widened to 0.70¢ (threshold 0.50¢, mid 0.204)
Top of Book: bid 0.200 / ask 0.207 | spread 0.70¢
Depth (±2¢): $11,772.91 -> $11,772.91
Binance BTCUSDT: $47,117.69 (+0.07% 60s)
Latency: wire 23.4ms | local proc 0.752ms
Time: 2026-12-19 23:18:56 UTC
```

---

## Measured Live Telemetry (`--dry-run`)

Verified live over an 18-second run against public Polymarket CLOB WS + Binance BTCUSDT WS (auto-discovered active BTC market: *Will Bitcoin dip to $40,000 by December 31, 2026?*):

| Metric | Polymarket CLOB WS (YES + NO) | Binance BTCUSDT WS |
|---|---|---|
| Endpoint | `wss://ws-subscriptions-clob.polymarket.com/ws/market` | `wss://data-stream.binance.vision/ws/btcusdt@trade` |
| Events (18s) | 148 (`book`: 2, `price_change`: 146; ~8.2 ev/s) | 417 trades (~23.2 tr/s) |
| Local processing time (monotonic) | **0.15 ms** median / **0.22 ms** p90 | **0.00 ms** median / **0.02 ms** p90 |
| Raw clock delta (`local_wall - exchange_ts`) | -30.24 ms median / -0.98 ms p90 *(see note)* | 104.69 ms median / 106.27 ms p90 |
| Reconstructed L2 Book | YES: 73b/106a ($11,078.94 ±2¢) / NO: 106b/73a ($44,267.48 ±2¢) | BTCUSDT $47,117.69 (+0.07% 60s) |

> **Latency Measurement Note:** Raw `local_wall_ms - exchange_ts_ms` includes NTP clock offset between the local host and exchange servers (here ~30–45 ms local clock lag relative to Polymarket). Local monotonic processing time (`time.perf_counter()`) isolates actual JSON parsing, L2 orderbook update, and alert evaluation overhead (< 0.25 ms p90).
>
> **Binance Port Note:** The feed uses `wss://data-stream.binance.vision/ws/btcusdt@trade` with automatic fallback to `wss://stream.binance.com:443/ws/btcusdt@trade` (port `9443` is intentionally avoided as it returns HTTP 451 in several regions).

---

## Quick Start

### 1. Install

```bash
git clone https://github.com/pluxurychmx/polymarket-clob-monitor.git
cd polymarket-clob-monitor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Run Live Without Telegram (`--dry-run`)

No API keys or tokens required:

```bash
PYTHONPATH=src python -m polymarket_monitor.main --dry-run --duration 20
```

Optional overrides:

```bash
PYTHONPATH=src python -m polymarket_monitor.main \
  --dry-run \
  --market-query bitcoin \
  --spread-cents 2.0 \
  --depth-drop-pct 35 \
  --prob-move-cents 4.0 \
  --cooldown-sec 60
```

### 3. Run With Telegram Bot

Copy `.env.example` to `.env` and set `TELEGRAM_BOT_TOKEN` (from `@BotFather`) and `TELEGRAM_CHAT_ID`:

```bash
cp .env.example .env
# edit .env
PYTHONPATH=src python -m polymarket_monitor.main
```

Telegram commands:
- `/start` — bot status & tracked market
- `/markets` — live YES/NO bid/ask, spread (¢), real `±2¢` USD depth, levels, BTCUSDT price & latency telemetry
- `/settings` — view thresholds or update live (e.g. `/settings spread_cents 2.5`, `/settings depth_drop_pct 35`, `/settings cooldown_sec 90`)

### 4. Run Unit Tests

```bash
pytest -v
```

---

## Scope & Limitations (Public Demo vs. Private Core)

This repository is intentionally scoped as a clean **Public Demo**:
- **Included:** Public read-only Polymarket Gamma/CLOB WS + Binance BTCUSDT WS, real L2 orderbook reconstruction, 3 core microstructure alerts, cooldown/dedup, Telegram interface, unit tests, `--dry-run` verification.
- **Not included (reserved for custom team deployments):** Multi-market fleet orchestration (50–500+ markets), historical depth/spread persistence (ClickHouse/TimescaleDB), cross-venue / CEX lead-lag divergence scoring, custom MM inventory/quote-skew risk hooks, webhook/Slack/PagerDuty routing, and private authenticated endpoints.
- **Security:** Zero trading keys, zero wallet access, zero order placement. Strictly read-only public market data.

---

## License

MIT
