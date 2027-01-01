# Yaniv Trade

An automated trader for US stocks, built from the "Micro-trading system" design document. It starts with pretend money, and real money stays locked until the gates in the document have passed on real prices.

It trades in these ways:

- **The day and the night strategy**, the main part of Mock. They hold from half an hour to one night, learned from ten years of prices, and try to improve themselves every evening.
- **Chart reading**, another way of deciding, without a model. It reads 27 charts live and buys index funds while the market as a whole leans up. On the Mock and the Test screen you choose which one you look at.
- **The live model**, in which a model decides by day too. Every ten minutes it says what it expects of 27 markets for the next hour, and buys the best ones.
- **The five-minute trades** of the design document, in twenty large stocks, decided once a second. They lost money in Test and in Mock even before costs, so in Mock they are off unless you turn them on.

> **Neither has been shown to make money with real orders.** Good past years are no promise. The prices made by `yaniv demo` are invented, and any profit on them means nothing.

- `engine/`: Python. Strategy, risk limits, pretend broker, tastytrade adapter, tests, API and command line.
- `web/`: Next.js. The screens: Test (past days), Mock (live prices, pretend money), Live (real money), Results, Stocks, Capabilities, and Control (modes and gates). In the code and the records, Mock is called `paper`.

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

## The day and the night strategy

Both run in Mock on Alpaca's free prices and share one pot of pretend money: $10,000 to start with. Only what is there is used, profits included, and nothing is ever borrowed. They only buy, and never sell borrowed shares. They use it one after the other: in the morning the night strategy sells, then the day strategy can use all of it, and a quarter of an hour before the close it ends, so that the night strategy can. No dollar is in two trades at once. They start by themselves once `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY` are set and the first learning is done. The code is in `engine/yaniv/plays/`.

**Night** (`night.py`, `ranker.py`, `features.py`). A quarter of an hour before the close it ranks the thousand most traded stocks and buys the 20 best at the price of the closing auction. It sells them at the price of the next opening auction. Funds are left out, and of two kinds of shares of one company only one is bought. Both trades happen while the market is open. The ranking comes from XGBoost models that learned, from every night since 2016, which stocks did better than the others until the next open. While the S&P 500 is below its average of 200 days, only half of the money is used. When it swung more than 1.25 times as much as usual in the last 20 days, the share falls further, in proportion (`calm.py`), and with it the number of stocks, down to 10 (`night.how_many`).

**Each stock has weights of its own** (`weights.py`). The model of the night strategy is shared: it learned from all stocks together. On top of it, each stock has a small set of weights that say how much every signal counts for this one. They are learned again every evening from its own nights, and are pulled toward zero, because ten years of one stock are only 2,500 nights. Both halves count the same, and the nightly lab may change that. Tried on past years: with a model of its own for every stock and nothing shared, the nights made much less (3 and 9 hundredths of a percent a night in the two halves of the years, instead of 18 and 17). With both together the order of the stocks was foreseen clearly better, and the profit grew by a little (to 20 and 17).

**Day** (`trend.py`, `minutes.py`). It knows how far each market usually is from its opening price at each time of day. When one has clearly risen further, it buys it. It looks every half hour, sells when the move fades, and sells everything at 15:45 New York time. It trades up to 8 of 27 markets: seven index funds and the twenty stocks. Each year's markets are chosen from the years before. Each trade gets a quarter of the money, or what is still free.

**Every distance is measured in the usual move of the stock itself** (`own.py`), which is worked out again every evening from its last 14 days. So a calm fund and a jumpy stock never share one percentage. The Mock screen shows the values of each market, and those of the day before. Also giving each market its own multiple of its usual move was tried for every setting. That was mostly luck: a multiple that was best for a stock in the past was hardly better for it later than that of another stock. So the multiple is shared, and the nightly lab may try others.

**What the pots did in the past**, in a replay as on the Test screen: $10,000, whole shares, after costs, only buying, with each year decided only by what was known before it (January 2019 to December 2026):

| | A year | 2019 to 2022 | 2023 to 2026 | Largest fall | Trades a day | A year with doubled costs |
| --- | --- | --- | --- | --- | --- | --- |
| Model: night and day strategy | 51% | 63% | 40% | 24% | 20 | 30% |
| Chart reading by day, and the nights | 49% | 56% | 42% | 22% | 22 | 30% |
| Live model by day, and the nights | 54% | 66% | 43% | 28% | 29 | 31% |
| The nights alone | 38% | 44% | 33% | 21% | 17 | 22% |
| The day strategy alone | 9% | 13% | 5% | 16% | 3 | 6% |
| Chart reading alone | 7% | 7% | 6% | 5% | 5 | 6% |
| Live model alone | 11% | 14% | 7% | 21% | 11 | 7% |
| S&P 500 fund, bought once and kept | 16% | 13% | 20% | 34% | | |

A trade here is a purchase together with its sale. These numbers are lower than those before January 2027 (58% a year), and more honest: the stocks are chosen with prices of 15:45 instead of the closing price, sold at the price of the real opening auction, a company that fails overnight counts as a loss, and nothing is sold short.

**Why 20 stocks and not 30.** This and the next two comparisons are from before these corrections. The best stocks of an evening made more than the ones after them: on the evenings with less money, 0.30% a night for the first ten, 0.17% for the next ten and 0.09% for the last ten. And with half of the money in 30 parts, one share of many stocks was too dear, so they were skipped. With 20 stocks the nights alone made 45% instead of 37% a year in 2019 to 2022, and 40% instead of 33% in 2023 to 2026, with about the same largest fall. With 10 they made still more, but the largest fall grew from 19% to 27%, and 2026 was worse. The number was chosen after looking at both halves.

The next comparison was made before that, with 30 stocks. With an eighth of the money for each day trade instead of a quarter, both made 43% a year with a largest fall of 20%, and with a quarter 50% and 23%: more of the money works by day, and a bad day costs more. In 18 comparisons with other numbers of markets and other costs, a quarter always made more than an eighth, but how much depends on which markets a year happens to pick.

The rule for wild markets took about 2% a year and cut the largest fall by a third, when it was measured with eighths. Nearly all of that difference comes from one crash, in 2020; between October and December 2026 the rule made the loss larger, 10% instead of 7%. Thirty stocks picked at random from the same thousand made nothing.

Expect clearly less from now on. The recipes were chosen by people who had seen these years, and an edge that is known gets smaller. The night strategy made most of its money in four of the eight years and lost in one. It assumes 0.025% lost per order at the open and at the close besides the fees.

**What an order costs by day** (`minutes.py`) was measured: the real gap between the prices to buy and to sell on 52 random moments of each market in 2023 to 2026, and on 460 moments at which the strategies traded. Half of it, plus a quarter, is charged for each order, from 0.002% for SPY to 0.062% for COIN. Two gaps in this: older years may have been dearer, and Mock and Test buy at the first price of a minute, which a real order may miss.

**Every evening** (`nightly.py`, `learn.py`, `lab.py`), 45 minutes after the close, the engine adds the newest prices, and a process of its own does the rest:

1. It works out what both strategies did that day, and makes a new model once a month.
2. For up to four hours it makes up changes to its own recipes: other settings, or new signals that it combines from prices and volume (`ideas.py`). Each is replayed on all years. The score that a change needs rises with the number of changes tried, because many tries always find something that looks good by luck.
3. A change that passes is watched on at least 21 new trading days. It takes over only if it stays ahead on them, and is dropped after 63 days otherwise.
4. The recipe before is watched too. If it does clearly better from then on, the strategy goes back to it.
5. It writes down what three ideas would have made that day, without any money (`watch.py`, on the Coach screen): staying out on weak evenings, letting three versions of the model choose together, and betting against stocks that rose strongly the day before. They looked good on past years, but not clearly enough.

The first time takes longer: about half an hour or more to load ten years of prices, and then roughly an hour of learning on a small server. It needs about 400 MB of free disk for a while, 220 MB afterwards, and 1 GB of memory. The prices include companies that are gone (`names.txt`), because without them any past looks too good.

**Test** replays both, with one pot of money, on any days since 2019 in some seconds. **Coach** shows what was learned, tried and changed. A restart loses nothing: the engine catches up with the prices of the right moment. The kill switch keeps both out of the market.

They never trade real money. They run only while Mock uses Alpaca's late prices, not with a tastytrade account.

## Chart reading

Another way of deciding in Mock and in a test (`engine/yaniv/plays/chart*.py`). It uses no model for that. Reading charts is what it does by day; at night its money works in the night strategy, as that of the model does. All of them trade every day, each with $10,000 of its own, so the switch “Who decides” can be moved at any time and the same day can be compared.

**What the books say, and what the prices say.** Books on reading a market as an auction (Steidlmayer, Dalton) describe it as in balance most of the time: buyers and sellers agree on a value, and a price that leaves it is sent back. Only when one side gives up does it move, until it finds the next balance. So a break in balance is to be distrusted, and one out of balance to be followed. Turned into rules and tried on every minute of 27 charts since 2016, this was the part that held up. 24 well-known single rules did not earn their costs: the 80% rule of the value area, its edges and its most traded price, the first hour's range, failed breaks, retests of a broken level, pullbacks to the average price, the average price since five days ago, closing gaps, and the last half hour.

**The balance of the market.** Each chart has three balance points for the day: the average price that was paid, yesterday's close and today's open. Half of its lean is on which side of these it is, the other half how far it has moved since yesterday, compared with a usual day. The average of all 27 is the lean of the market, from −100% to 100%. Older points, like yesterday's value area or the average price of five days, added nothing.

**When it trades.** At the full and the half hour, and 10 and 20 minutes after each, it looks at the lean. From 40% up it buys SPY, QQQ, SMH and XLK, each one only if it has risen by at least 0.4 of its own usual day since yesterday. It sells when the lean falls below 20%, when a trade has lost half a usual day of that fund, or at 15:45 New York time. The money is divided into 12 parts, one for each fund and each of the three clocks. It only buys.

Until the end of 2026 there were three styles that waited for prices to break through turning points, levels and shapes, and also bet on falling prices. This simple one made about as much with far fewer rules, so fewer of them can be luck. Without the nights it made 7.5% a year in 2019 to 2022 and 6.2% in 2023 to 2026, with a largest fall of 5%.

**Trades of five minutes** were tried in every one of these ways and lost money in all of the earlier styles: after five minutes a price is on average almost where it was, and the costs are paid each time. More than about seven trades a day also made less with every trade that was added, and 20 to 40 a day lost.

A learned filter was tried on 2.5 million breaks and turns, with 38 numbers about each, and every year judged by a model of the years before. With average costs it seemed to earn up to 5% a year. But it chose wild minutes, in which the real gap was two to four times as wide. With the gap that was measured on 340 of its trades, 2023 to 2026 came out between −4% and +0.4% a year in all variants. So it was not built.

**Records.** At the bottom of the Mock screen is a table with a row for every day and way of deciding. It opens to every trade of that day and to what the engine said, and all trades can be downloaded for a spreadsheet. Each day also has the money that was traded (everything bought and everything sold), the total balance at its end, the dollars that were invested, and the move of the Nasdaq (QQQ, from close to close) (`plays/records.py`). Nothing is removed from it when the pretend money is set again.

**With the nights.** After its last trade of the day, its money buys the same stocks as that of the model, as many as it can pay for, and sells them at the next open (`runner.Purse`). The table above has the result. Most of it is made at night, by the same stocks. The choices differ only in what they do by day, and a bad night hits both at once.

**Speed.** A decision over all 27 charts takes well under a millisecond, and the Mock screen shows the time that was measured today. The free prices arrive 17 minutes late, which no speed can change. Real-time prices need a broker, and chart reading is not connected to one: it only runs in Mock.

**Past days.** The first evening after an update, or right after the start, the engine loads every minute of the 27 charts since 2016 once (about 35 minutes, 400 MB) and reads them. After that a test takes seconds. Mock does not wait for it.

## The live model

The third way of deciding in Mock and in a test (`engine/yaniv/plays/live_model.py`, `live_learn.py`). By day a model decides too, and at night its money works in the night strategy. It has $10,000 of its own. The fixed rules of the other two are not touched by it.

**What it does.** Every half hour it says for each of the 27 markets how much it expects it to rise in the next hour. If that is more than twice what buying and selling costs, it buys, the best ones first and four at most. It keeps them while it expects any further rise, and sells everything at 15:45 New York time. There are three such clocks, ten minutes apart, each with models and a third of the money of its own, so something is decided every ten minutes. Each trade gets a twelfth of the money, in the nearest number of whole shares that the free money pays for. It only buys.

**What it knows.** 32 numbers about each market, nearly all of them measured in its own usual move of a day: how far it is from yesterday's close, the open, the average price paid, and the high and low of the day; how it moved in the last 10 to 120 minutes and the last days; how busy it is compared with other days at that time; the lean of all charts; and the same for the S&P 500 fund and the average market. The same code makes them for learning, for a test and for Mock, and a test checks that no later minute changes any of them.

**How it learns** (XGBoost, the average of three models for each clock). In a test every year is decided by models that learned only from the years before it. Each month new models learn from all days since 2016. That happens in the evening, in a process of its own, and took 2.5 minutes and 0.9 GB of memory on four processors.

**What to expect.** It knows only very little: what it expected and what came agree just slightly more often than chance, which shows over thousands of trades and not in a week. By day alone it made 14% a year in 2019 to 2022 and 7% in 2023 to 2026, and lost a little in three of the eight years. It is also the best of about twenty variants that were tried on these same years, so part of the result is luck. Its largest fall is larger than that of the other two. Give it some months of new days before you compare it.

## From here to real money

The gates are about the five-minute trades.

| Gate | What it needs | How |
| --- | --- | --- |
| 1. Data | Two years of real prices without gaps | Alpaca keys, `yaniv download`, then **Check now** in the app |
| 2. Past data | 500 trades, and on 60 unseen days a steady profit after costs from at least 100 trades, also with the running cost paid and with costs doubled | `yaniv refresh`, `yaniv backtest` while trying ideas, then `yaniv gate 2` |
| 3. App | All nine practice emergencies pass | Buttons on a running test |
| 4. Mock | 20 trading days and 20 trades on live prices, at least 80% of them the same as in a replay | tastytrade account, approve the weights from gate 2, then **Start the mock trial** |
| 5. Small live | 20 days at $750 a position, real costs at most 1.25 times the assumed ones | **Switch to live** |
| 6. Scale up | A profitable month before each doubling | **Double it** |

`yaniv backtest` leaves the last 60 stored days alone. Every `yaniv gate 2` looks at them, so run it only when you have settled on a setup. After a look it runs again only when 20 newer trading days have been added, and every look stays on the list in the app. The engine counts the combinations you try and refuses the gate after 20. If gate 2 fails, the document says to stop.

What passes is what trades. When gate 2 passes, it fits the final signal weights the same way and offers them on the mode page. The mock trial and the first switch to live need those weights, or later weekly ones made the same way, and the same settings and stock instructions. Your own notes may change. After the switch you may change settings, and the app then says on every screen that live trading differs from what was tested.

Gate 2 also needs past Fed, inflation, jobs and earnings dates for the days it tests, and names what is missing. The first three are built in for December 2024 to December 2026; `yaniv refresh` loads the earnings dates.

Every limit used by the gates is in `engine/yaniv/thresholds.py`, with its reason.

With Alpaca keys set, the engine loads the newest 85 trading days by itself, newest first, and keeps them up to date. Unfinished days are saved as they load, so a stop loses less than a minute of work. After that it goes on with older days in the background, up to about two years or until the disk is almost full.

### Low risk, high risk or custom

The Capabilities screen starts with three choices. Under **Custom** you set all 26 capabilities yourself. The values behind **Low risk** and **High risk** come from a trained XGBoost model.

- **When.** The first training starts by itself as soon as 11 days of prices are stored, before older days are loaded. It repeats when twice as many days are in, up to 60, and later after every 5 newer days. It pauses while a test runs and while Mock or Live is trading, and goes on after a restart or an update, unless the update changes how trades are made. The "Automatic coach" checkbox turns the repeats off. It also repeats when an update changes how trades are made, because the old result no longer holds.
- **What it learns from.** Every stock once a minute, and every moment that looks like one of the three setups under looser entry rules. That gives thousands of examples a day. It first learns what usually follows any moment, then what is different when a setup is there.
- **What it looks at.** 18 numbers: the six signals of the weighted sum, order flow and price moves over longer spans, the waiting orders, similar stocks, the market, volatility and the spread (`strategy/model.py`).
- **Which version.** Six versions compete: looking up to 5, 15 or 30 minutes ahead, each with all 18 numbers or only with the first six and the setups. The one whose 30 best trades a day did best after costs is used. They have to fit into the three places for open trades, so a version that holds too long for 30 trades is out. A day is always judged by a model that was not fitted on it.
- **How it chooses.** It replays the older days with up to 8 levels of eagerness, then with other values for the stop loss, profit target and time limit, and with the flow exit on or off. A longer hold starts with a wider stop.
- **Goals.** Both modes make 30 to 50 trades a day (see below). High risk takes the most profit after costs. Low risk puts half the money into each trade, counts a dollar lost on a bad day three times, and beyond the 30 only takes trades that are expected to earn what they cost.
- **Check.** The newest quarter of the days is replayed once at the end, and the screen shows that result.

Choosing a mode puts its settings and its model to use together. You can choose one while the first training still runs; it then starts in Mock when the training is done. Nothing else changes without your click, also when a newer training is ready. The Test screen has the same three choices, for that test only, and can compare two of them. A mode cannot be chosen while Live is on. No mode borrows money, sells short, trades outside regular hours or turns the stop loss off, and the daily loss limit, kill switch and gates stay as they are.

### Trades a day

Every mode makes at least 30 and at most 50 trades a day, in Test and in Mock (`pace.py`). The two numbers are a capability, so Custom can change them.

- **At least.** The hours in which a trade may open are divided over the trades that are still to be made. After half of such a share without a trade, the entry rules loosen and the expected move that is needed starts to drop. After a whole share, any expected gain is enough, and soon after that the best signal at that moment. If no place is free then, the oldest trade is closed.
- **At most.** When trades come faster than the limit allows, the needed move doubles with each one too many. The limit then lasts all day, and the best moments get in.
- **What still comes first.** The daily loss limit, the kill switch, three open positions, the spread filter, quiet hours, news and earnings pauses, and the written rules of each stock. So a day that is stopped, starts late or closes early can end with fewer.
- **What it costs.** Trades that are only made to reach the number are not expected to pay for themselves. They are marked in the log, and Why, under Performance, shows what these filler trades made. Live trading refuses them: with real money, the lower number has to be 0.

### The coach

With 65 days stored, the coach starts by itself and repeats when 5 newer days are in. It runs while Mock and Live are not trading, saves after every day it replays, and keeps the server awake until it is done.

1. **Learn.** It leaves the newest 20 days alone. On the older ones it fits two kinds of models, always judging a day with a model that was not fitted on it: a weighted sum of the signals (ridge regression) and small decision trees (XGBoost). The one in use stays unless the other beats it with a score of 2. Then it tries up to 16 other values for the stop loss, profit target, time limit and entry strictness. All stocks move together. A stock gets its own value only after 20 trades and with a score of 3 on its own days.
2. **Check.** Exactly one candidate is replayed on the 20 newest days, next to your current setup.
3. **Decide.** It proposes the candidate only if it made money there after costs, in at least 20 trades, and beat the current setup with a score of 2.
4. **Ask.** The Coach screen shows the result either way. Nothing changes until you approve it, and never while live trading is on.

**When stocks are added** to `universe.py`, a running engine gives them their starting settings at its next start and loads their prices for the stored days. Those days stay usable meanwhile. The model in use goes on with the stocks it was trained on. The risk modes train again once nine of ten stored days have every stock.

**Would news help?** On the same screen, a separate measurement (`day_news.py`, `day_search.py`) runs after each new day, from 11 stored days on. It collects Benzinga's articles through Alpaca, and 8-K filings from the SEC when `SEC_USER_AGENT` is set, starting 45 days before the first stored day. News is counted, not read. A small model of its own guesses each stock's next half hour, first with what the trading model sees, then also with the kind of day, then also with the counted news. An addition "helps" with a score of 3 on 40 or more days that the model was not fitted on. It never changes a trade, and it is not part of the code that decides when the risk modes are trained again.

**Which small trades would pay for themselves?** Also only a measurement (`wide.py`, `wide_search.py`, `micro_search.py`). It collects two years of five-minute prices of about 320 large US stocks, SPY and QQQ through Alpaca, in `bars_5min/`, and tries two kinds of small trades. It starts by itself and repeats after five new days.

- **With fixed rules**, in all of the stocks and the two funds: breakouts of stocks with a busy opening, big overnight jumps on heavy trading, strong stocks on a weak morning, sharp drops within half an hour (with normal and with waiting orders), and index funds that break out or drop sharply. The rules were written down before any was tried, so all days count. They only buy, and hold nothing overnight. A purchase before 10:00 pays double, and a waiting order counts as filled only when the price went past it. A way "pays" when it made money after costs in both halves of the time with a score of 3 on 40 or more days. "Right, but costs eat it" means that the gain before costs is real and smaller than the costs.
- **Chosen by a model**, in our twenty: holding for 30 minutes, one hour, two hours or until the close, each with one model that learned from our stocks only, one that learned from all of them, and two models that guess separately how far a price moves and which way. Every half hour each way buys the two stocks it likes best. Models only learn from earlier days than those they are judged on. A way "pays" when it made money after costs and beat buying at any time, both with a score of 3, on 40 or more days. The model that learned from all stocks is also tried when it may pick from all of them.

The list holds stocks that are large today, which flatters every way of buying.

**Would holding strong stocks for weeks pay?** The third measurement (`slow.py`, `slow_search.py`) replays daily prices since 2016. Once a month it takes the hundred most traded stocks of that time and holds the 10 or 20 that rose most over the past year without the last month, or the 10 that XGBoost likes best. It decides after a close, trades at the next open, and pays 0.05% for each purchase and sale. Each rule also runs with a brake, which sells half while SPY is 2% below its average of 200 days, until it is 2% above. Everything runs from four start days and is averaged, because one start day can be lucky by several points a year. To pass, a rule must beat both SPY and all hundred stocks by 2 points a year, in both halves of the time, with a score of 2. The list includes about a hundred companies that were bought or went under, written down from memory. If Alpaca has prices for fewer than three quarters of them, the rule must be 7 points ahead instead. It takes a few minutes, repeats after 21 new days, and keeps no prices.

XGBoost is only used to learn. Approved trees are stored as plain numbers, and the trading engine reads them without the library. Gate 2 and `retune` fit the kind of model that is in use, so what is tested is what trades.

It never touches position size, the daily loss limit, the kill switch or the gates. Approved settings were chosen with those newest days, so gate 2 does not accept them as unseen days any more. The thresholds are in `thresholds.py`. The "Automatic coach" checkbox under Capabilities turns it off.


The training, the coach and the measurements above only run while the five-minute trades are on.

Without a tastytrade account, Mock runs on Alpaca's free prices, 17 minutes late. When the engine starts in the middle of a day, it catches up from the open or from where it stopped. The mock trial and live trading need real-time prices and refuse the late ones.

The gates need two years: use `yaniv download` for those.

That download is slow on Alpaca's free plan: expect several days for two full years. You can stop it and start it again; it continues with the days that are missing.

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
| `retune` | Refits the signal weights now, without the coach |
| `broker-check --sandbox` | Signs in to tastytrade's practice system, and places and cancels one order |

## Put it online

**Engine, on Fly.io.** Run exactly one server. If a second one runs by mistake, a lock in the shared database lets only one of them trade real money; the other waits and alerts you. Two engines with separate databases are not protected.

```bash
cd engine && fly launch --no-deploy --copy-config && fly volumes create data --size 10 --region iad
```

Set the values from `engine/.env.example` with `fly secrets set`. Leave out `LOCAL_NO_LOGIN`, `DATA_DIR` and `AUTO_STOP`. Then:

```bash
cd engine && fly deploy --ha=false
```

**Database, on Neon.** Create a free project and set its address as `DATABASE_URL`. Either address that Neon shows will do: the engine always uses the direct one, because the lock above does not work through Neon's connection pool.

**Interface, on Vercel.** Import the repository with `web` as the root directory. Set `NEXT_PUBLIC_ENGINE_URL` to the Fly address and `CRON_SECRET` to a long random text. Set the engine's `UI_ORIGIN` to the Vercel address. A daily job at 12:00 UTC wakes the engine before the market opens, Monday to Saturday.

Open the app and create your passkey with the setup code. Add a second passkey on another device from the mode page. There you can also remove the passkey of a lost device, which signs out every other device, or sign out everywhere. Switching to live and changing passkeys ask for your passkey again.

"Access for Claude" on the same page makes a key with which a helper can read every screen and `GET /diagnostics` (the last log lines, memory, disk and how far the learning is), but change nothing: any other request is refused. The key is shown once, works for 90 days, and ends when you turn it off, make a new one or sign out everywhere. The engine's log is kept in `engine.log` in the data folder, so it survives restarts.

If every passkey is lost, set `RECOVERY_CODE` to a new text of 16 characters or more in the engine's secrets and deploy. "I lost my passkey" on the sign-in screen then creates one new passkey and signs out every other device. Each code works once. Remove it afterwards.

With `AUTO_STOP=1`, the engine turns itself off after ten minutes in which nobody has the app open, no test runs, no prices are loading and no trading day is running or about to start. Settings, trades and prices are on the volume and stay.

## Tests

```bash
cd engine && .venv/bin/pytest && .venv/bin/ruff check .
```

Set `TEST_DATABASE_URL` to run the database tests on Postgres. That test **erases** the database it is given.

`web/tests/e2e.cjs` and `web/tests/sign-in.cjs` check the screens in a browser. `web/tests/plays.cjs` does the same for the two strategies, chart reading and the live model, with `engine/tests/plays_server.py`: an engine on a made-up market whose clock can be moved. They need Playwright, which is not installed with the app; the first lines of each file say how to start them.

## Not proven yet

- **tastytrade, SEC, BLS and the Bank of Israel were never called for real.** Their message formats come from the official libraries and public documentation, and are tested only against copies of those messages. Start with `yaniv broker-check --sandbox`.
- **Neon, R2 and Telegram have not been used with a deployed engine.** The database layer was tested on a local Postgres.
- **Live prices may be thinned out.** tastytrade can combine quotes that arrive close together, which weakens the order-flow signal. Past quotes are therefore combined in the same way, ten a second at most, but that rate is an assumption. Every evening the engine compares the live volume and order flow with Alpaca's record and alerts you when they differ.
- **Earnings dates are estimates** until you confirm them on each stock's page. A stock is not traded in its estimated window. The January 2027 jobs report date is also a guess.
- **Past Tesla delivery dates and bank earnings days are not in the calendar**, so past tests trade on those days where live trading would pause.
- **Leverage has no effect today.** Three positions of at most 25% never exceed 75% of the account.
- **Extended hours work only in Test**, and need prices downloaded with `--extended`.
- Whether tastytrade accepts residents of Israel, and how the profit is taxed, are still open questions for you.
