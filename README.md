# Yaniv Trade

An automated trader for ten large US stocks, built from the "Micro-trading system" design document. It decides once a second, holds for seconds to minutes, and starts with pretend money. Real money stays locked until the gates in the document have passed on real prices.

> **It has not been shown to make money.** The starting signal weights were set by hand. The prices made by `yaniv demo` are invented, and any profit on them means nothing.

- `engine/`: Python. Strategy, risk limits, pretend broker, tastytrade adapter, tests, API and command line.
- `web/`: Next.js. The five screens (Live, Capabilities, Stocks, Results, Test), plus a page for modes and gates behind the PAPER/LIVE label.

## Try it on your own computer

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), and Node 20.9 or newer. No accounts are needed.

```bash
cd engine && uv venv && uv pip install -e ".[dev]" && cp .env.example .env
```

```bash
cd engine && .venv/bin/yaniv demo && .venv/bin/yaniv serve
```

In a second terminal:

```bash
cd web && npm install && npm run build && npm start
```

Open http://localhost:3000 and start a replay on the Test screen.

## From here to real money

| Gate | What it needs | How |
| --- | --- | --- |
| 1. Data | Two years of real prices without gaps | Alpaca keys, `yaniv download`, then **Check now** in the app |
| 2. Past data | 500 trades and a profit after costs on 60 unseen days | `yaniv backtest` while trying ideas, then `yaniv gate 2` |
| 3. App | All nine practice emergencies pass | Buttons on a running test |
| 4. Paper | 20 trading days on live prices, close to a replay | tastytrade account, then **Start the paper trial** |
| 5. Small live | 20 days at $750 a position, real costs at most 1.25 times the assumed ones | **Switch to live** |
| 6. Scale up | A profitable month before each doubling | **Double it** |

`yaniv backtest` leaves the last 60 stored days alone. Every `yaniv gate 2` looks at them, so run it only when you have settled on a setup. The engine counts the combinations you try and refuses the gate after 20. If gate 2 fails, the document says to stop.

The download is slow on Alpaca's free plan: expect several days for two full years. You can stop it and start it again; it continues with the days that are missing.

## Commands

Run from `engine/` as `.venv/bin/yaniv <command>`.

| Command | What it does |
| --- | --- |
| `serve` | Runs the engine and its API |
| `demo` | Fills an empty data folder with made-up prices |
| `download` | Downloads past prices, newest first |
| `refresh` | Updates calendar, company results, exchange rates and stock profiles |
| `backtest` | Long test that always learns on earlier days and trades later ones |
| `gate 1\|2\|3\|5` | Checks a gate and records the answer |
| `retune` | Refits the signal weights now instead of on Saturday |
| `broker-check --sandbox` | Signs in to tastytrade's practice system, and places and cancels one order |

## Put it online

**Engine, on Fly.io.** Run exactly one server: two would both trade the account.

```bash
cd engine && fly launch --no-deploy --copy-config && fly volumes create data --size 10 --region iad
```

Set the values from `engine/.env.example` with `fly secrets set`. Leave out `LOCAL_NO_LOGIN`, `DATA_DIR` and `AUTO_STOP`. Then:

```bash
cd engine && fly deploy --ha=false
```

**Database, on Neon.** Create a free project and set its address as `DATABASE_URL`.

**Interface, on Vercel.** Import the repository with `web` as the root directory. Set `NEXT_PUBLIC_ENGINE_URL` to the Fly address and `CRON_SECRET` to a long random text. Set the engine's `UI_ORIGIN` to the Vercel address. A daily job at 12:00 UTC wakes the engine before the market opens, Monday to Saturday.

Open the app and create your passkey with the setup code. Add a second passkey on another device from the mode page.

## Tests

```bash
cd engine && .venv/bin/pytest && .venv/bin/ruff check .
```

Set `TEST_DATABASE_URL` to run the database tests on Postgres. That test **erases** the database it is given.

## Not proven yet

- **tastytrade, Alpaca, SEC, BLS and the Bank of Israel were never called for real.** Their message formats come from the official libraries and public documentation, and are tested only against copies of those messages. Start with `yaniv broker-check --sandbox`.
- **The Fly, Neon, R2, Telegram and Vercel setup has not been deployed.** The database layer was tested on a local Postgres.
- **Live prices may be thinned out.** tastytrade can combine quotes that arrive close together, which changes the order-flow signal compared with Alpaca's full record. The evening comparison checks volume, not quotes.
- **Earnings dates are estimates** until you confirm them on each stock's page. A stock is not traded in its estimated window. The January 2027 jobs report date is also a guess.
- **Leverage has no effect today.** Three positions of at most 25% never exceed 75% of the account.
- **Extended hours work only in Test**, and need prices downloaded with `--extended`.
- Whether tastytrade accepts residents of Israel, and how the profit is taxed, are still open questions for you.
