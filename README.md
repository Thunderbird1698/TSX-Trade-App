# TSX Paper-Trading Desk

A paper-trading desk for Canadian stocks and ETFs — TSX only, CAD only,
no broker, no real money. Built for a $100 paper-trading test: scan the
TSX for opening-range breakouts, plan the trade (stop, target, size),
replay the rest of the session 10,000 times before you risk a paper
dollar, and record paper fills against a $100 paper account with hard
guardrails.

Original code, written from scratch for the TSX. Python 3.8+ standard
library only — no pip packages, no npm, no build step. The desk itself
needs no API keys or signup; optional Pushover phone alerts use your own
Pushover keys from environment variables.

## Quick start

```bash
python3 server.py
# open http://127.0.0.1:8000
```

That's it. The server binds to localhost only. Stop it with Ctrl+C.

## How the desk works

One trade, one pipeline — the same shape every time:

```
scan -> plan -> simulate -> risk check -> paper ticket -> paper fill
```

| Step | What it does |
| --- | --- |
| **Scanner** | Daily setups across ~60 liquid TSX names: 20-day breakout, bull flag, reclaim of the 20-day average, RSI(14) oversold, oversold bounce. Plus opening-range breakouts (first 15 minutes, 5-minute bars). |
| **Entry timer** | Watches bar by bar. Entry triggers on the first *completed* 5-minute close above the range high. After 15:30 ET the window closes. |
| **Exit planner** | Stop at the range midpoint, target at 1R (one times the risk), flat by 15:55 ET. Day trades never carry overnight. |
| **Time Machine** | Replays the rest of the session 10,000 times, drawing 5-minute candles from the stock's own last 60 days at that time of day — plus a backtest of the same rule on those 60 real sessions. Percentages sum to 100. A simulation, not a prediction. |
| **Budget / sizing** | Shares = floor(max loss per trade / risk per share), capped by cash and by max position %. Whole shares only, never rounded up. |
| **Risk manager** | PASS or BLOCK with reasons: max loss, daily loss, trades per day, reward:risk, entry window, position size, cash, account floor. A separate *skeptic* checklist (earnings headlines, thin volume, overextended RSI) warns but never blocks. |
| **Paper broker** | Renders a plain-English ticket. An order is READY only if risk passed that exact order today. A paper fill needs your explicit "yes" in the UI, then updates the paper portfolio and the trade log (JSON + CSV export). |

The desk also has price alerts (stop / target / flat-by), an editable
guardrails panel, and optional Pushover phone notifications.

## Pushover phone notifications (optional)

When configured, the server scans on its own every 10 minutes during the
entry window — weekdays 09:45–15:30 ET (10:45 AM–4:30 PM Atlantic) — and
sends the top 5 paper candidates to your phone. Only candidates with
today's data, a triggered or waiting opening range, a sizable position,
and a **PASS** risk verdict are sent. Triggered breakouts rank first;
waiting candidates are labelled `WAITING`. By default a notification is
sent only when the top list changes, so you are not pinged with the same
list every 10 minutes. No notification is sent in demo mode, outside the
entry window, or when no candidate passes the risk check.

Each message includes ticker, price, setup, entry, stop, target, share
count, and max loss. It is a candidate list, not an order: open the desk,
review the plan/news/Time Machine, and record any paper trade yourself.

### Setup

1. In your Pushover dashboard, copy your **User Key**.
2. Create a Pushover application (for example, `TSX Paper Desk`) and copy
   its **API Token**.
3. Set both values as environment variables. Do not paste them into
   `data/config.json`, chat, or GitHub.

Windows PowerShell (current terminal only):

```powershell
$env:PUSHOVER_USER_KEY = "your-user-key"
$env:PUSHOVER_APP_TOKEN = "your-app-token"
python server.py
```

Windows persistent variables (open a new terminal afterwards):

```powershell
setx PUSHOVER_USER_KEY "your-user-key"
setx PUSHOVER_APP_TOKEN "your-app-token"
```

macOS/Linux:

```bash
export PUSHOVER_USER_KEY="your-user-key"
export PUSHOVER_APP_TOKEN="your-app-token"
python3 server.py
```

Then open the desk and use **Phone notifications (Pushover) → Send test
notification**. The same panel shows whether notifications are configured
and what the last scan did.

Notification settings live in `data/config.json` (no secrets there):
`pushover_enabled`, `pushover_interval_minutes` (default 10),
`pushover_top_n` (default 5), `pushover_only_on_change` (default true;
set false if you want a message every scan even when the list is the
same), `pushover_priority`, `pushover_sound`, and `pushover_device`.

## The guardrails ($100 test)

Defaults in `data/config.json`, editable in the UI:

| Rule | Default |
| --- | --- |
| Account start | $100 CAD |
| Stop trading entirely at | $70 account value |
| Max loss per trade | $2 |
| Max daily loss | $10 |
| Max trades per day | 3 |
| Min reward:risk | 1.0 |
| No entries before / after | 09:45 / 15:30 ET |
| Flat by | 15:55 ET |
| Position cap | 75% of account |
| Options / margin / short | Not allowed |

## The paper-trading gate

Do not trade real money with this app — it cannot place a real order,
and that is deliberate. The plan this desk was built for:

1. Paper-trade for **7–14 days and 50+ paper trades**.
2. Review the log: win rate, average win vs average loss, whether the
   guardrails held.
3. Only then decide, separately, whether a small live test makes sense —
   with a broker of your choice, outside this app.

## Data

- Prices come from Yahoo Finance's public chart endpoints
  (`query1`/`query2.finance.yahoo.com/v8/finance/chart/<TICKER>.TO`).
  They are free and unofficial: they can lag, change, or rate-limit you.
  Check anything that matters against your broker before acting on it.
- Headlines come from Yahoo Finance's public RSS feed; earnings and
  filings context comes from the same public sources.
- Polite by design: short pauses between requests, a fallback host on
  429/5xx, and a disk cache under `data/cache/`.
- **Demo mode:** if Yahoo is unreachable, the app serves bundled
  synthetic XIU.TO bars (`data/sample_bars_xiu.json`, clearly labelled)
  so the desk can be tried offline. Demo data is never presented as
  live prices.

## TSX facts built in

- Tickers use the `.TO` suffix on Yahoo Finance (e.g. `XIU.TO`).
- Market hours 09:30–16:00 ET, flat by 15:55 ET. Currency CAD.
- Canada has **no pattern-day-trader rule** like the US $25,000 minimum.
- Short-term trading gains in Canada are generally taxed as income.
  That is a fact, not tax advice — talk to a professional.
- The universe (`data/universe.json`) is ~60 liquid names: the big ETFs,
  the Big Six banks, energy, materials, rails, telecoms, utilities,
  consumer, and tech. Edit the file to add or remove names.

## Project layout

```
server.py            HTTP server + JSON API (localhost:8000)
common.py            Eastern Time helpers, JSON file helpers
yahoo.py             Yahoo Finance fetch + disk cache
demo.py              bundled synthetic XIU.TO bars (offline/demo mode)
scanner.py           daily setups + opening-range breakouts
entry.py             entry trigger (first 5-min close above the range)
exit.py              stop at range midpoint, target 1R, flat by 15:55
timemachine.py       10,000-replay Monte Carlo + 60-session backtest
budget.py            position sizing from max loss per trade
risk.py              PASS/BLOCK risk checks + skeptic warnings
broker.py            paper tickets, your yes, paper fills, trade log
news.py              Yahoo headlines + today's move
pushover_notify.py   Pushover ranking, message format, API sender
static/              index.html, app.js, styles.css (single-page app)
data/                universe.json, config.json, sample bars, cache, state
tests/               stdlib unittest suite (offline fixtures)
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

55 tests, all offline: scanner setup detection, RSI values, sizing math
(including "never round up"), risk PASS/BLOCK cases, Time Machine
percentages summing to 100, Pushover ranking/message/API payload, and
the full paper-broker flow (propose → yes → fill → portfolio + log).

## API

All JSON on `http://127.0.0.1:8000`:

| Route | What |
| --- | --- |
| `GET /api/health` | status, demo mode, market clock |
| `GET /api/universe` | the TSX universe |
| `GET /api/quote?ticker=XIU` | last price, prev close, change % |
| `GET /api/scan` | daily setups (+ ORB for tickers with setups) |
| `GET /api/plan?ticker=XIU` | entry/stop/target, sizing, risk verdict |
| `GET /api/simulate?ticker=XIU` | Monte Carlo + backtest |
| `GET /api/news?ticker=XIU` | headlines + today's move |
| `GET /api/portfolio` | cash, positions, account value, guardrails |
| `POST /api/portfolio {"reset": true}` | restart the paper account at $100 |
| `GET/POST /api/orders` | propose an order (runs the risk check) |
| `POST /api/orders/approve` | `{"fingerprint", "reply": "yes"}` |
| `POST /api/orders/fill` | `{"fingerprint", "price": ...}` — paper fill |
| `GET /api/trades`, `GET /api/trades.csv` | paper trade log |
| `GET/POST /api/config` | guardrails |
| `GET/POST /api/alerts`, `GET /api/alerts/check` | price alerts |
| `GET /api/notify/status` | Pushover scheduler status (no secrets) |
| `POST /api/notify/test` | send a Pushover test notification |
| `POST /api/notify/run` | scan now and send top candidates |

## Disclaimer

Not financial advice. This is software that reads public data and does
arithmetic. It does not know your situation and it cannot see the future.
Most people who day trade lose money. You can lose money. Decide for
yourself, and talk to a licensed professional if you need advice.

## Contributing

Fork it, keep it paper-only, and keep new code standard-library-only so
anyone can run it with a bare Python install. If you add a data source,
say where it comes from and what its limits are. Tests for new math are
expected — `tests/` runs offline.

## License

MIT. See `LICENSE`.
