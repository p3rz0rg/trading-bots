# Trading Bots — Multi-Pair Crypto (Kraken or Bitvavo) + EU ETFs (Interactive Brokers)

Two rule-based trading bots with a market scanner, backtesting engine, a daily broker check, unit tests, a React dashboard, and a Docker setup for running them 24/7 on Linux, a Mac or a Synology NAS.

The main setup is for investors **in the EU/EEA**: EUR accounts, EU-compliant (UCITS) ETFs, and brokers that accept EU residents — Kraken or Bitvavo for crypto and Interactive Brokers for ETFs.

**Small account?** The crypto bot can also run on **Bitvavo**, whose fees are about a third of Kraken's, so a winning trade still makes money with €50. See [Crypto bot: Bitvavo, for small accounts](#crypto-bot-bitvavo-for-small-accounts), and the [fee calculator](docs/FEES.md) for the numbers.

**Outside the EU?** The ETF bot also comes in an Alpaca version that trades US-listed ETFs. See [Outside the EU: Alpaca version](#outside-the-eu-alpaca-version) at the end.

> **Read [What fees do to the 1% target](#what-fees-do-to-the-1-target) before trading crypto live.** Since 9 July 2026, Kraken's lowest fee tier costs more than the default +1% take profit earns, so with the default settings every "winning" crypto trade on Kraken loses money. On Bitvavo it doesn't.

> **Not financial advice.** Backtests are simulations. Paper trade for at least 90 days before using real money, and never trade money you can't afford to lose.

---

## Contents
1. [How the system fits together](#how-the-system-fits-together)
2. [Why Interactive Brokers instead of Alpaca](#why-interactive-brokers-instead-of-alpaca)
3. [The rules](#the-rules)
4. [Files](#files)
5. [Paper vs live mode](#paper-vs-live-mode)
6. [ETF bot: setting up Interactive Brokers](#etf-bot-setting-up-interactive-brokers)
7. [Crypto bot: Kraken keys](#crypto-bot-kraken-keys)
8. [Crypto bot: Bitvavo, for small accounts](#crypto-bot-bitvavo-for-small-accounts)
9. [Your .env file](#your-env-file)
10. [Installation on Linux](#installation-on-linux)
11. [Installation on Mac](#installation-on-mac)
12. [Running 24/7: Docker and Synology NAS](#running-247-docker-and-synology-nas)
13. [Daily broker check](#daily-broker-check)
14. [Running the dashboard](#running-the-dashboard)
15. [Putting it on GitHub](#putting-it-on-github)
16. [Costs](#costs)
17. [What fees do to the 1% target](#what-fees-do-to-the-1-target)
18. [How much money you need](#how-much-money-you-need)
19. [Market scanner](#market-scanner)
20. [Troubleshooting](#troubleshooting)
21. [Known limitations](#known-limitations)
22. [Best practices](#best-practices)
23. [Outside the EU: Alpaca version](#outside-the-eu-alpaca-version)
24. [Changelog](#changelog)

---

## How the system fits together

1. **`rules.py`** is the single source of truth. Every risk rule is a pure, tested function. Both bots import it, and neither can bypass it.
2. **`scanner.py`** scores symbols 0–5 against the entry conditions. It's a standalone tool and also the engine inside the crypto bot.
3. **`crypto_bot.py`** trades on Kraken or Bitvavo (`exchanges.py` holds the connection to each). Every 15 minutes it takes the top 30 **EUR** pairs by volume, drops any that fail the liquidity filter, and enters only 5/5 scores, with at most 3 positions open across all pairs.
4. **`etf_bot.py`** trades six EU (UCITS) ETFs on Xetra in EUR through **Interactive Brokers**. Every entry goes in as a bracket order, so the take profit and stop loss sit at the broker from the start.
5. **`etf_logic.py`** holds the ETF bot's pure helpers (ETF list, market hours, price rounding, saved state), so they can be tested without a broker.
6. **`backtest.py`** tests the strategy on historical data, including fees and slippage.
7. **`reconcile.py`** is the daily broker check: it compares what the bots saved with what Kraken or Bitvavo and IBKR actually report, and never trades.
8. **`ops.py`** keeps the bots healthy when they run unattended: safe shutdown, heartbeat, freeze watchdog, saved state and optional phone alerts. **`healthcheck.py`** reads the heartbeat for Docker.
9. **`dashboard.jsx`** shows everything in the browser. **`trade_journal.csv`** records every trade from both bots.

## Why Interactive Brokers instead of Alpaca

This project started on Alpaca. For EU residents that doesn't work, for two reasons:

- **Alpaca doesn't open individual accounts in the EU.** Alpaca's European business is a service for companies building their own apps.
- **EU retail investors can't buy US-listed ETFs** (SPY, QQQ, IWM, …) at any broker. EU rules require a "Key Information Document" that US fund issuers don't publish. The fix is the European (UCITS) version of the same fund, which tracks the same index and trades in EUR.
- **Interactive Brokers serves EU residents** through Interactive Brokers Ireland, has a full trading API, a free paper-trading account, and its EU accounts aren't subject to the US Pattern Day Trader rule.

The old ETF list is mapped like this:

| Old (US) | New (EU / Xetra, EUR) | Fund | ISIN |
|---|---|---|---|
| SPY | **SXR8** | iShares Core S&P 500 | IE00B5BMR087 |
| QQQ | **SXRV** | iShares Nasdaq 100 | IE00B53SZB19 |
| IWM | **ZPRR** | SPDR Russell 2000 US Small Cap | IE00BJ38QD84 |
| XLK | **QDVE** | iShares S&P 500 Information Technology | IE00B3WJKG14 |
| XLV | **QDVG** | iShares S&P 500 Health Care | IE00B43HR379 |
| XLE | **QDVF** | iShares S&P 500 Energy | IE00B42NKQ00 |

SXR8 also replaces SPY as the benchmark for "is this ETF beating the market?". Before going live, check each ISIN on justetf.com; if IBKR can't find a ticker, the bot logs it and skips that ETF.

Kraken needed no change: it's licensed across the EU, including Slovakia. The crypto bot now trades EUR pairs by default so you can fund it by SEPA transfer without currency conversion.

## The rules

| # | Rule | Value |
|---|------|-------|
| 1 | Take profit | Exit at **+1%** (default; each bot can set its own, see [.env](#your-env-file)) |
| 2 | Position size | Max **10%** of the portfolio per position |
| 3 | No overtrading | Both bots: max **2 new entries a day**. Crypto: 24h cooldown per pair, max 3 open positions. ETF: 2-day cooldown per ETF, max 4 open positions |
| 4 | Circuit breaker | No new entries for the rest of the day after a **-2%** daily loss |
| 5 | Signal quality | Crypto enters only on **5/5** conditions; 4/5 is not a trade |
| 6 | Liquidity | Crypto pairs need **5M+** 24h volume (in EUR) and a spread of **0.2% or less** |

Also built in: a 0.5% stop loss, a VIX fear filter for ETFs (no entries at 25+, halve positions at 30+, sell everything at 40+), the trade journal and a kill switch.

## Files

```
trading-bots/
├── .env.example      # Template for your settings (copy to .env)
├── .gitignore        # Keeps .env, logs, state and the journal off GitHub
├── README.md         # This file
├── RUNBOOK.md        # Short day-to-day operating guide
├── requirements.txt  # Python libraries
├── rules.py          # All risk rules (pure logic, fully tested)
├── crypto_bot.py     # Multi-pair crypto bot (Kraken or Bitvavo), scanner-driven
├── exchanges.py      # Connections to Kraken and Bitvavo: prices, orders, rounding rules
├── etf_bot.py        # Interactive Brokers ETF bot (UCITS ETFs on Xetra)
├── etf_logic.py      # ETF bot helpers: ETF list, market hours, rounding, saved state
├── etf_bot_alpaca.py # Alpaca ETF bot (US-listed ETFs) for users outside the EU
├── scanner.py        # Market scanner: top 30 Kraken pairs / 13 EU ETFs
├── backtest.py       # Backtesting engine with fees and slippage
├── reconcile.py      # Daily broker check: bots' saved state vs. Kraken / IBKR (read-only)
├── ops.py            # Safe shutdown, heartbeat, freeze watchdog, state files, alerts
├── healthcheck.py    # Heartbeat check used by Docker
├── test_bots.py      # 119 unit tests
├── dashboard.jsx     # React dashboard
├── Dockerfile        # One image for all bots
├── docker-compose.yml# Bots, IB Gateway and the broker check as containers
├── .dockerignore     # Keeps .env and data out of the image
├── DOCKER.md         # Guide: Docker on Linux and Mac
├── SYNOLOGY.md       # Guide: Synology NAS
└── docs/
    ├── fee-calculator.xlsx  # Spreadsheet: what one trade earns after fees, by exchange and account size
    └── FEES.md              # How the calculator works, formula by formula
```

Files created while running (never commit these): `.env`, `trade_journal.csv`, `crypto_state.json`, `etf_state.json`, `etf_alpaca_state.json`, `reconcile_report.txt`, `heartbeat_*`, `*.log`, `*.out`, `venv/`, and with Docker the `data/` folder that holds all of them.

---

## Paper vs live mode

Both bots read `PAPER` from `.env`, and it defaults to `true`. To switch one bot on its own, set `ETF_PAPER` or `CRYPTO_PAPER`; either one overrides `PAPER` for that bot.

| | `PAPER=true` (default) | `PAPER=false` |
|---|---|---|
| **ETF bot** | Trades your **IBKR paper account** (fake money, real prices). Log into IB Gateway with your paper login. | Real money. Log into IB Gateway with your live login. |
| **Crypto bot** | Kraken has no paper account, so the bot **simulates** fills locally: real prices and signals, nothing sent to Kraken. **No keys needed.** Starting balance €10,000 (change with `PAPER_START_EQUITY=`). | Real orders on Kraken with your real balance. |

**Safety check:** IBKR paper account numbers start with `DU`. The ETF bot refuses to start if `PAPER=true` but IB Gateway is logged into a live account, or the other way round.

The bots print which mode they're in at startup. If you ever see `⚠️ LIVE` when you didn't expect it, press Ctrl+C immediately.

---

## ETF bot: setting up Interactive Brokers

The ETF bot doesn't use API keys. Instead, you run **IB Gateway**, a small program from IBKR that you log into, and the bot connects to it on your own computer.

### 1. Open an account
Apply at interactivebrokers.ie (IBKR's EU company). Choose:
- **Base currency: EUR** — the ETFs trade in EUR, so no currency conversion.
- **Account type: Cash** is enough (the bot never borrows or shorts).
- **Pricing: Tiered** — cheapest for orders under about €5,000.

### 2. Create the paper account
Once the account is approved, log into **Client Portal** on the IBKR website. Under **Settings**, find **Paper Trading Account** and create it. You get a separate paper username and password. Paper account numbers start with `DU`.

### 3. Install IB Gateway
Download **IB Gateway (stable)** from the IBKR website for Mac or Linux and install it.
- Use **version 10.51 or newer**. From December 2026 IBKR refuses API connections from older versions, and the `ib_async` library this bot uses needs it.
- Mac: open the downloaded installer and follow the steps.
- Linux: make the downloaded `.sh` installer executable and run it:
```bash
chmod +x ~/Downloads/ibgateway-*.sh
~/Downloads/ibgateway-*.sh
```

### 4. Log in and switch on the API
1. Start IB Gateway, choose **IB API** and **Paper Trading**, and log in with your **paper** username.
2. Open **Configure → Settings → API → Settings** and check:
   - **Socket port** is `4002` (paper). Live uses `4001`. It must match `IB_PORT` in `.env`.
   - **Read-Only API** is **off** (otherwise the bot can't place orders).
   - **Allow connections from localhost only** is **on**.
3. Under **Lock and Exit**, set an **auto-restart** time outside Xetra hours (for example 23:45). IB Gateway restarts once a day, and IBKR asks you to log in again from time to time. The bot reconnects on its own after either.

### 5. Market data
By default the bot reads daily prices from **Yahoo Finance**, which is free and needs no setup (`ETF_DATA_SOURCE=yahoo`). Orders still go to IBKR.

If you'd rather use IBKR's own data, set `ETF_DATA_SOURCE=ibkr` and subscribe to German/Xetra ETF data in Client Portal (a monthly fee; IBKR requires a minimum account balance for data subscriptions). For the paper account, also switch on **sharing market data with the paper account** in Client Portal. Without a subscription you'll see `error 162: No market data permissions`.

### 6. How the ETF bot trades
- Checks the market every 15 minutes during Xetra hours (Mon–Fri 09:00–17:30 Berlin time).
- An entry is a **bracket order**: a limit buy, plus a take profit (+1%) and stop loss (-0.5%) that IBKR holds for you **good-till-cancelled**. If the bot, IB Gateway or your computer stops, the exits still work.
- If a bot position ever has no take profit or stop at IBKR (for example after you cancelled one by hand), the bot places them again.
- **Your own holdings are left alone.** If you already own, say, SXR8 in the same account, the bot never trades, halves or sells it, and won't buy SXR8 itself. The bot only manages ETFs it bought (saved in `etf_state.json`).
- An ETF whose single share costs more than 10% of your account is skipped (the log says so).

---

## Crypto bot: Kraken keys

Only needed for live mode.
1. Log in at kraken.com → **Settings → API → Create API key**.
2. Permissions: tick **Query Funds** and **Create & Modify Orders** only. **Never tick Withdraw.**
3. Copy the **API Key** and the **Private Key**. The Private Key is about 88 characters and often ends in `==`. It's shown only once.

---

## Crypto bot: Bitvavo, for small accounts

Bitvavo is a Dutch crypto exchange with a MiCA licence from the Dutch regulator (AFM), so it serves Slovakia and the rest of the EU. It trades against the euro, and SEPA deposits are free. Its entry-tier fees on EUR markets are **0.15% maker / 0.25% taker**, against Kraken's 0.40% / 0.80%.

Why that matters for a small account: both exchanges charge a percentage, so the account size doesn't change the maths, but the fee level does. With the default +1% / −0.5%:

| | Kraken | Bitvavo |
|---|---|---|
| A "winning" trade, after fees | loses money | keeps about 0.5% of the trade |
| Win rate needed to break even | impossible | ≈ 67% (≈ 53% with maker fees) |

The bot's rules are the same on both. Only the connection changes.

**Use Bitvavo:**
1. Create and verify an account at bitvavo.com.
2. **Paper first:** set `CRYPTO_EXCHANGE=bitvavo` in `.env` and keep `PAPER=true`. Paper mode uses Bitvavo's public prices and needs no key.
3. For live mode, create a key: Bitvavo → **Settings → API** → create an API key. Give it **View** (read-only) and **Trade digital assets** only. **Never tick Withdraw digital assets.** Copy the key and the secret right away.
4. In `.env`: `BITVAVO_API_KEY`, `BITVAVO_API_SECRET`, and `BITVAVO_OPERATOR_ID`. Bitvavo requires an operator ID on every order, a number that identifies the bot within your account. Any whole number works; the default is `1001`. Keep it the same once you've started.
5. Leave `CRYPTO_FEE_PCT` unset: it then defaults to Bitvavo's 0.25%. Set it to `0.15` to see the maker case in paper mode.

**Switching exchange with positions open:** the bot refuses to start if `crypto_state.json` holds open positions on the other exchange, because it can't sell coins that are on Kraken through Bitvavo. Let them close (or sell them by hand), then switch.

Bitvavo's minimum order is about €5 in its EUR markets, so with €50 and the 10% rule, each trade sits right at the minimum. Some trades will be skipped as too small.

---

## Your .env file
```bash
cp .env.example .env
nano .env
```
The settings, with what each one does:
```
PAPER=true

KRAKEN_API_KEY=your-kraken-api-key
KRAKEN_SECRET_KEY=your-kraken-private-key
QUOTE_CURRENCY=EUR
PAPER_START_EQUITY=10000

IB_HOST=127.0.0.1
IB_PORT=4002
IB_CLIENT_ID=11
ETF_DATA_SOURCE=yahoo

CRYPTO_TAKE_PROFIT_PCT=1
CRYPTO_STOP_LOSS_PCT=0.5
ETF_TAKE_PROFIT_PCT=1
ETF_STOP_LOSS_PCT=0.5
```
- `QUOTE_CURRENCY`: `EUR` (default) or `USD` — which Kraken pairs the crypto bot trades.
- `IB_PORT`: `4002` for IB Gateway paper, `4001` for live (TWS uses `7497` / `7496`).
- `IB_CLIENT_ID`: any number; change it only if another program already uses 11. The broker check connects as this number + 50, so it never clashes with the bot.
- `CRYPTO_EXCHANGE`: `kraken` (default) or `bitvavo`. See [Crypto bot: Bitvavo](#crypto-bot-bitvavo-for-small-accounts).
- `CRYPTO_FEE_PCT`: the exchange's fee per side, in percent. Leave it out for the default: `0.80` on Kraken, `0.25` on Bitvavo. Used for paper fills and the startup fee warning.
- `BITVAVO_API_KEY`, `BITVAVO_API_SECRET`, `BITVAVO_OPERATOR_ID`: only for Bitvavo in live mode.
- `NOTIFY_URL`, `RECONCILE_AT`: phone alerts and the time of the daily broker check, see [Daily broker check](#daily-broker-check).
- The **Docker** settings (`COMPOSE_PROFILES`, `PUID`, `TWS_USERID`, …) are explained in [DOCKER.md](DOCKER.md#set-up-the-project). Without Docker you can leave them as they are.
- `*_TAKE_PROFIT_PCT` / `*_STOP_LOSS_PCT`: in percent. Values outside 0.1–10 are ignored and the defaults (1 and 0.5) are used. Read [What fees do to the 1% target](#what-fees-do-to-the-1-target) before changing them, and change one thing at a time.
- No quotes and no spaces around `=`. Save in nano with Ctrl+X → Y → Enter.

---

## Installation on Linux

Works on Ubuntu 24.04, Debian 12 and Raspberry Pi OS (bookworm), which all ship Python 3.11 or newer. **You need Python 3.11 or newer** (the IBKR library requires it).

IBKR's Linux IB Gateway installer is for standard 64-bit PCs (x64). On a Raspberry Pi, run the crypto bot there, or check IBKR's website for an ARM version before planning to run the ETF bot on it.

**1. Install the tools**
```bash
sudo apt update
sudo apt install python3 python3-pip python3-venv git -y
python3 --version
```
If it says 3.10 or older (Ubuntu 22.04), upgrade to Ubuntu 24.04 or install a newer Python before continuing.

**2. Get the code**
```bash
cd ~
git clone https://github.com/YOUR_USERNAME/trading-bots.git
cd trading-bots
```
Replace `YOUR_USERNAME` with your real GitHub username. Or unzip the download into your home folder and `cd ~/trading-bots`.

**3. Virtual environment and libraries**
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```
In every new terminal, run `cd ~/trading-bots && source venv/bin/activate` first.

**4. Set up IBKR and `.env`** — see [ETF bot: setting up Interactive Brokers](#etf-bot-setting-up-interactive-brokers) and [Your .env file](#your-env-file).

**5. Verify** — run each command separately:
```bash
python3 test_bots.py
```
It must end with `Ran 119 tests ... OK`.
```bash
python3 backtest.py --demo
python3 scanner.py --market crypto
python3 scanner.py --market stocks
```

**6. Start the bots**, each in its own terminal. For the ETF bot, IB Gateway must be running and logged in first.
```bash
python3 crypto_bot.py
```
```bash
python3 etf_bot.py
```
Stop a bot with Ctrl+C. Emergency exit for all the ETF bot's positions: `python3 etf_bot.py --kill`.

**7. Run 24/7 with systemd (optional)**

Create a service for the crypto bot:
```bash
sudo nano /etc/systemd/system/cryptobot.service
```
Paste this, replacing `YOUR_USERNAME` (find it with `whoami`):
```ini
[Unit]
Description=Crypto Trading Bot
After=network-online.target

[Service]
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/trading-bots
ExecStart=/home/YOUR_USERNAME/trading-bots/venv/bin/python3 crypto_bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```
Start it and make it start on boot:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now cryptobot
```
Repeat with `etfbot.service` and `etf_bot.py` for the ETF bot. The ETF bot waits and retries every minute until IB Gateway is reachable, so it's fine if it starts first. IB Gateway itself is a desktop program that needs you to log in, so keep it running in your desktop session.

Daily commands:
```bash
sudo systemctl status cryptobot
sudo journalctl -u cryptobot -f
sudo systemctl restart cryptobot
sudo systemctl stop cryptobot
```
Restart the service after every code or `.env` change.

---

## Installation on Mac

Works on Apple Silicon (M1–M4) and Intel Macs, macOS 12 or newer. All commands go in the **Terminal** app (Cmd+Space → type "Terminal").

### Step 1 — Install Homebrew
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```
At the end, Homebrew prints "Next steps" commands to add it to your PATH. **Copy and run them.** On Apple Silicon they look like:
```bash
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"
```
If macOS asks to install "Command Line Developer Tools", click Install and wait.

### Step 2 — Allow comments in pasted commands
The Mac Terminal (zsh) treats `#` as normal text by default, so a pasted line like `python3 test_bots.py  # note` breaks. Turn comment support on once:
```bash
echo 'setopt interactivecomments' >> ~/.zshrc
source ~/.zshrc
```

### Step 3 — Install Python, Node.js and git
```bash
brew install python node git
```
Check the versions:
```bash
$(brew --prefix)/bin/python3 --version
node --version
```
Python must be 3.11 or newer and Node 18 or newer. Always type `python3`, not `python`.

### Step 4 — Get the code
```bash
cd ~
git clone https://github.com/YOUR_USERNAME/trading-bots.git
cd trading-bots
```
Or unzip the download into your home folder and `cd ~/trading-bots`.

### Step 5 — Virtual environment and libraries
Create the venv with **Homebrew's** Python, not the old Python 3.9 that comes with Apple's developer tools:
```bash
$(brew --prefix)/bin/python3 -m venv venv
source venv/bin/activate
python3 --version
pip install -r requirements.txt
```
Your prompt now starts with `(venv)`. In every new Terminal window, run `cd ~/trading-bots && source venv/bin/activate` first.

If you already had a venv from the Alpaca version, or `python3 --version` inside it says 3.9 or 3.10, rebuild it:
```bash
deactivate
rm -rf venv
$(brew --prefix)/bin/python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Step 6 — Set up IBKR and `.env`
See [ETF bot: setting up Interactive Brokers](#etf-bot-setting-up-interactive-brokers) and [Your .env file](#your-env-file). Finder hides `.env`; press **Cmd+Shift+.** to show hidden files.

### Step 7 — Verify, then run
Run these **one at a time**:
```bash
python3 test_bots.py
```
It must end with `Ran 119 tests ... OK`.
```bash
python3 backtest.py --demo
python3 scanner.py --market crypto
python3 scanner.py --market stocks
python3 crypto_bot.py
```
For the ETF bot, start IB Gateway and log in, then open a new Terminal tab (Cmd+T):
```bash
cd ~/trading-bots && source venv/bin/activate
python3 etf_bot.py
```

### Step 8 — Keep the Mac awake
A sleeping Mac stops the bots and IB Gateway. Either run a bot with `caffeinate`, which keeps the Mac awake only while it runs:
```bash
caffeinate -i python3 crypto_bot.py
```
Or stop the Mac sleeping while it's plugged in:
```bash
sudo pmset -c sleep 0
```
The ETF bot's take profits and stops are held at IBKR, so they keep working even while the Mac sleeps. The crypto bot's exits don't: they only happen while the bot runs.

### Step 9 — Auto-start with launchd (optional)
Create the file:
```bash
nano ~/Library/LaunchAgents/com.cryptobot.plist
```
Paste this, replacing `YOURUSERNAME` (find it with `whoami`):
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.cryptobot</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOURUSERNAME/trading-bots/venv/bin/python3</string>
    <string>crypto_bot.py</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/YOURUSERNAME/trading-bots</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/Users/YOURUSERNAME/trading-bots/crypto_bot.out</string>
  <key>StandardErrorPath</key><string>/Users/YOURUSERNAME/trading-bots/crypto_bot.out</string>
</dict>
</plist>
```
Commands:
```bash
launchctl load ~/Library/LaunchAgents/com.cryptobot.plist
launchctl list | grep cryptobot
tail -f ~/trading-bots/crypto_bot.log
launchctl unload ~/Library/LaunchAgents/com.cryptobot.plist
```
These start the bot (and auto-start it at login), check it's running, watch the log, and stop it. Repeat with `com.etfbot.plist` and `etf_bot.py` for the ETF bot. After any code or `.env` change, unload and load again.

---

## Running 24/7: Docker and Synology NAS

The bots can run in Docker containers that start by themselves, restart after a crash, a freeze or a power cut, and stop safely without cutting off an order. All their files stay in one `data` folder.

- **Linux or Mac:** [DOCKER.md](DOCKER.md)
- **Synology NAS:** [SYNOLOGY.md](SYNOLOGY.md)

In short, once Docker is installed:
```bash
mkdir -p data
cp .env.example .env      # then set COMPOSE_PROFILES, PUID/PGID and the rest
docker compose up -d --build
docker compose ps         # each bot should show (healthy)
```
Run only **one copy** of each bot. If they already run on your laptop, stop them there first.

The plain `python3` setup above and systemd/launchd still work; Docker is optional.

---

## Daily broker check

`reconcile.py` compares what each bot saved with what the broker reports. It only reads; it never places, changes or cancels an order.

```bash
python3 reconcile.py                 # both bots
python3 reconcile.py --only crypto   # or --only etf
```
It prints a short report, appends it to `reconcile_report.txt`, and exits with code 1 if it found an error.

| Level | Meaning |
|---|---|
| ❌ ERROR | Kraken or Bitvavo shows less of a coin than the crypto bot thinks it holds; or an ETF position has no stop loss at IBKR; or more shares are for sale than are held, or sell orders exist with no shares (either could open a short position if filled). |
| ⚠️ WARN | An ETF position has no take profit at IBKR, or a broker couldn't be reached. |
| ℹ️ INFO | Coins or ETFs you hold yourself, which the bots leave alone; paper mode. |
| ✅ OK | Matches. |

In paper mode the crypto check has nothing to compare (the trades are simulated), so it just reports that. The ETF check needs IB Gateway running.

**Run it every day.** Docker does this for you (the `reconcile` container, at `RECONCILE_AT`, default 21:00 UTC). Without Docker, add a cron job (`crontab -e`):
```
0 21 * * * cd ~/trading-bots && ./venv/bin/python3 reconcile.py >> reconcile.out 2>&1
```

**Phone alerts (free):** set `NOTIFY_URL` to an [ntfy](https://ntfy.sh) topic and install the ntfy app. Problems from the check, and a bot restarting after a freeze, are sent there. See [DOCKER.md → Phone alerts](DOCKER.md#phone-alerts).

---

## Running the dashboard

The dashboard is a React app. You need Node.js 18+ (Mac: installed in Step 3; Linux: below).

**Linux only — install Node.js:**
```bash
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install nodejs -y
node --version
```

**Both systems:**
```bash
cd ~
npm create vite@latest bot-dashboard -- --template react
cd bot-dashboard
npm install
npm install recharts
cp ~/trading-bots/dashboard.jsx src/App.jsx
npm run dev
```
Open `http://localhost:5173`.

**If you only see Vite's "Get started" page:** the dashboard file didn't replace the starter page. Newer Vite versions ask *"Install with npm and start now?"* during setup — answer **No**, otherwise the server starts before the `cp` step runs. To fix an existing project: stop the server (Ctrl+C), run `cp ~/trading-bots/dashboard.jsx src/App.jsx`, check that `head -5 src/App.jsx` mentions `recharts`, run `npm run dev` again, then hard-refresh the browser (Cmd+Shift+R / Ctrl+Shift+R). If `ls src` shows `App.tsx` instead of `App.jsx`, the project was made with the TypeScript template; delete the folder and recreate it with `--template react`.

To view it from your phone on the same Wi-Fi, run `npm run dev -- --host` and visit `http://YOUR_COMPUTER_IP:5173`. Find the IP with `ipconfig getifaddr en0` (Mac) or `hostname -I` (Linux).

The dashboard shows **illustrative example data**. It isn't yet connected to `trade_journal.csv`.

---

## Putting it on GitHub

### First time
1. Create an empty repo at **github.com/new** named `trading-bots`. Choose **Private**, and do **not** tick "Add a README".
2. Create a token: GitHub → profile picture → **Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token (classic)**. Tick **repo**, generate, and copy the `ghp_...` token right away.
3. Push, replacing `YOUR_USERNAME` with your real username:
```bash
cd ~/trading-bots
git init
git add .
git status
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/trading-bots.git
git push -u origin main
```
When asked, the **username** is your GitHub username and the **password** is the token. Nothing appears on screen while you paste it; just press Enter.

**Before committing, check `git status`.** If `.env`, `etf_state.json` or `trade_journal.csv` is in the list, stop: the `.gitignore` file is missing. Copy it from the zip first.

### Updating with a new version
```bash
cd ~/trading-bots
git add -A
git commit -m "Describe what changed"
git push
```

### If you pushed your `.env` by accident
Revoke the Kraken (and, if you use it, Alpaca) keys immediately and create new ones. Deleting the file from GitHub isn't enough, because it stays in the history. (The `.env` holds no IBKR password; you log in inside IB Gateway.)

---

## Costs

**Kraken:** market data and paper mode are free. Fees only on filled orders. Since **9 July 2026**, the lowest Kraken Pro tier is **0.40% maker / 0.80% taker**. "Maker" means your order waits in the order book; "taker" means it fills straight away against someone else's order. Fees drop with more than $2,500 of trading in 30 days (0.30% / 0.60%), and again from $10,000 of trading or $20,000 held on Kraken (0.22% / 0.38%). Check the current table at kraken.com/features/fee-schedule.

**Bitvavo:** market data and paper mode are free, SEPA deposits are free. Entry tier on EUR markets: **0.15% maker / 0.25% taker**, lower from €100,000 of trading in 30 days. Check bitvavo.com/en/fees.

The crypto bot buys at the ask price, which fills straight away (taker). Its sells are limit orders at the mid price, which may wait (maker) or fill straight away. `CRYPTO_FEE_PCT` (default 0.80 on Kraken, 0.25 on Bitvavo) sets the fee it assumes for paper fills and the fee warning.

**Interactive Brokers (Tiered pricing, Xetra):** 0.05% of the order value with a **€1.25 minimum per order**, plus small exchange and clearing fees (about €0.15). For a €1,000 order that's about **€1.40 per side**. No monthly account fee.

**Market data:** Yahoo Finance (default) is free. IBKR's own data is optional and costs a monthly fee.

---

## What fees do to the 1% target

One €1,000 trade (10% of a €10,000 account), with the default +1% take profit and -0.5% stop:

| | Win | Loss | Win rate needed to break even |
|---|---|---|---|
| **ETF on IBKR** (≈€1.40 each way) | ≈ +€7.20 | ≈ −€7.80 | ≈ 52% |
| **Crypto, Kraken maker** (0.40%) | ≈ +€2.00 | ≈ −€13.00 | ≈ 87% |
| **Crypto, Kraken taker** (0.80%) | ≈ **−€6.10** | ≈ −€21.00 | **impossible** |
| **Crypto, Bitvavo maker** (0.15%) | ≈ +€7.00 | ≈ −€8.00 | ≈ 53% |
| **Crypto, Bitvavo taker** (0.25%) | ≈ +€5.00 | ≈ −€10.00 | ≈ 67% |

Want to try other settings, fees or account sizes? The spreadsheet [`docs/fee-calculator.xlsx`](docs/fee-calculator.xlsx) does these sums for you, and [`docs/FEES.md`](docs/FEES.md) explains every formula in it.

**At Kraken's current lowest tier, the crypto bot's default settings can't make money.** On Bitvavo they can, if about two thirds of trades win. Paying the taker fee on the way in and out costs 1.6%, which is more than the 1% target, so even a "win" loses money. With maker fees it needs 87% winners, which a short-term strategy won't reach. On startup the bot prints a `💸` warning when this is the case. Keep the crypto bot in paper mode until the numbers work, for example:

| Crypto settings | Fee each way | Win rate needed |
|---|---|---|
| +2% target, −0.5% stop | 0.40% (maker) | ≈ 52% |
| +2% target, −0.5% stop | 0.80% (taker) | ≈ 84% |
| +2% target, −1% stop | 0.40% (maker) | ≈ 60% |
| +3% target, −1% stop | 0.40% (maker) | ≈ 45% |

A wider target is reached less often, so these aren't promises; they're the lines paper trading has to beat. The bot itself doesn't yet place maker-only orders, so its real fees today sit between the two rows.

The €1.25 IBKR minimum matters at this size: for a €1,000 order it's 0.125% each way, while for a €5,000 order it's only 0.05%. A larger account makes the ETF bot's costs much lighter.

With a **2%** take profit, the ETF bot's break-even win rate drops to about 31%. But a 2% target is reached less often. Only paper trading tells you which works better: compare the win rate in `trade_journal.csv` with the break-even line above.

To test a different target, change `ETF_TAKE_PROFIT_PCT` or `CRYPTO_TAKE_PROFIT_PCT` in `.env`, restart that bot, and leave everything else unchanged.

---

## How much money you need

**Paper trading costs nothing** on either broker: no deposit and, for crypto, no keys. Start there.

**Interactive Brokers (ETF bot):** IBKR has no account minimum, but the bot's rules decide what's sensible:

- **One share must fit in 10% of the account** (Rule 2). The bot skips any ETF where one share costs more than that, so a small account trades only the cheaper ETFs.
- **The €1.25 minimum fee per order** dominates small trades. With the default +1% / −0.5%, the win rate needed to break even depends on the account size:

| Account | Trade size (10%) | Win rate needed |
|---|---|---|
| €2,500 | €250 | above 100%: can't win |
| €5,000 | €500 | ≈ 71% |
| €10,000 | €1,000 | ≈ 52% |
| €25,000 | €2,500 | ≈ 41% |

So about **€10,000** is where the ETF bot's costs stop dominating; below about €5,000 fees eat the strategy. These figures assume about €2.80 of fees per round trip, as in [Costs](#costs).

**Kraken (crypto bot):** Kraken's smallest order is a few euros (it depends on the coin, for example 0.0001 BTC), so the bot can technically trade from around €100. But Kraken's fees are a percentage, so a bigger account doesn't fix them; only a lower fee tier or different settings do (see the table above). With the current defaults, **don't fund Kraken for this bot yet**.

**Bitvavo (crypto bot, for small accounts):** fees are a percentage too, but low enough that a winning trade keeps money at any size. With €50 each trade is about €5, right at Bitvavo's minimum, and a win earns a few cents: it's for learning how the bot behaves with real orders, not for income. Paper trade on Bitvavo first (`CRYPTO_EXCHANGE=bitvavo`, `PAPER=true`, `PAPER_START_EQUITY=50`).

---

## Market scanner

Scores a wider universe than the bots' watchlists, 0–5 by how many entry conditions pass.
```bash
python3 scanner.py --market crypto
python3 scanner.py --market stocks
```
`crypto` scans the top 30 pairs in your `QUOTE_CURRENCY` on `CRYPTO_EXCHANGE` (Kraken by default); add `--exchange bitvavo` to scan Bitvavo instead. `stocks` scans 13 EU (UCITS) ETFs on Xetra, including MSCI World, Emerging Markets, All-World, STOXX 600 and DAX funds, using free Yahoo data. Neither needs keys.

🟢 READY means all 5 conditions are met. 🟡 n/5 is watchlist only — **never trade partial signals.** The scanner on its own never places trades.

---

## Troubleshooting

| Error | Cause and fix |
|---|---|
| `Can't reach IB Gateway at 127.0.0.1:4002` | IB Gateway isn't running or logged in, the API port is different, or the API is off. Check step 4 of [setting up IBKR](#etf-bot-setting-up-interactive-brokers). The bot retries every minute. |
| `PAPER=true but IB Gateway is logged into LIVE account` | You logged into IB Gateway with your live username. Log out and choose **Paper Trading**, or set `PAPER=false` deliberately. |
| `error 162: No market data permissions` | `ETF_DATA_SOURCE=ibkr` without a data subscription. Set `ETF_DATA_SOURCE=yahoo`, or subscribe and share the data with your paper account. |
| `… not found at IBKR — skipped` | IBKR didn't recognise that ticker on Xetra. Check the ISIN on justetf.com; the bot carries on with the others. |
| `one share … is more than 10% of the account` | That ETF is too expensive for Rule 2 at your account size. Expected behaviour, not an error. |
| `Order rejected … price does not conform to the minimum price variation` | Very rare: IBKR changed a tick rule. Restart the bot so it reloads the rules. |
| `ERROR: Could not find a version that satisfies the requirement ib_async>=3.1` | Your Python is older than 3.11. Rebuild the venv with a newer Python (Linux step 1, Mac step 5). |
| `API server version` / connection closes right after connecting | IB Gateway is older than 10.51. Install the current stable IB Gateway. |
| `unittest.loader._FailedTest` / `module '__main__' has no attribute '#'` | You pasted a command with a `#` comment on a Mac. Enable comments (Mac step 2) or run the command without the comment. |
| `scanner.py: error: unrecognized arguments: # no keys needed` | Same cause as above. |
| `Invalid base64-encoded string` | The Kraken secret is wrong. Use the Kraken **Private Key** in `KRAKEN_SECRET_KEY`, with no quotes or spaces. |
| `KRAKEN_API_KEY / KRAKEN_SECRET_KEY missing` | You're in live mode without Kraken keys. Add them, or set `PAPER=true`. |
| `BITVAVO_API_KEY / BITVAVO_API_SECRET missing` | Live mode on Bitvavo without a key. Add it, or set `PAPER=true`. |
| A Bitvavo error that mentions `operatorId` | Set `BITVAVO_OPERATOR_ID` in `.env` to a whole number, with no quotes. |
| `Bitvavo error 105` or HTTP 429 | Too many requests: Bitvavo blocks the key for a minute. The bot carries on after that. If it keeps happening, check nothing else uses the same key. |
| A Bitvavo error about the API key, signature or permissions | Usually a wrong key or secret, or a key without Trade permission. Create a new key with View + Trade. Also check the computer's clock is right: signed requests are only valid for 10 seconds. |
| `holds open positions on kraken, but CRYPTO_EXCHANGE is bitvavo` | You switched exchange with positions open. Switch back until they're closed. |
| `NotOpenSSLWarning ... LibreSSL` | Your venv uses Apple's old Python 3.9. Rebuild it with Homebrew Python (Mac step 5). |
| `ModuleNotFoundError` | The venv isn't active (`source venv/bin/activate`), or you didn't run `pip install -r requirements.txt` after updating. |
| `command not found: brew` | Run Homebrew's PATH commands from Mac step 1, then open a new Terminal. |
| `command not found: python` | Use `python3`. |
| `Password authentication is not supported` | GitHub needs a token, not your password. See [Putting it on GitHub](#putting-it-on-github). |
| `Repository not found` / URL contains `YOUR_USERNAME` | Replace `YOUR_USERNAME` with your real username: `git remote set-url origin https://github.com/REALNAME/trading-bots.git` |
| Dashboard shows only Vite's "Get started" page | The dashboard wasn't copied into `src/App.jsx`. See [Running the dashboard](#running-the-dashboard). |
| Bot stops overnight | The computer slept. See Mac step 8, or use systemd on Linux. |

---

## Known limitations

- **Crypto exits live in the bot, not at Kraken.** The crypto bot saves its open positions in `crypto_state.json` and picks them up after a restart, but while it's off, nothing watches their take profit and stop. Keep downtime short (Docker restarts it by itself). The ETF bot's exits are held at IBKR, so they work even while it's off.
- **The Bitvavo connection is new.** It's built from Bitvavo's API documentation and tested against a simulated Bitvavo (signatures are checked against Bitvavo's own example), but not yet against a live Bitvavo account. Run it in paper mode first, then live with a few euros, and watch the first orders in Bitvavo's app.
- **A crash right after a fill** could leave a coin on Kraken that the bot didn't save. The daily broker check spots it (as "Kraken shows more than the bot holds").
- **Yahoo Finance prices are unofficial and about 15 minutes delayed.** That's fine for a strategy built on daily bars, but it's not a guaranteed feed. Switch to `ETF_DATA_SOURCE=ibkr` if it becomes unreliable.
- **Xetra holidays aren't modelled.** On those days the ETF bot may place entries that simply don't fill and expire at the close.
- **The journal only records fills it sees.** Trades that complete on a day the ETF bot wasn't running are missing from `trade_journal.csv`. Your IBKR statements always have everything.
- **The VIX measures US market fear.** It suits these ETFs because they mostly hold US stocks. If the VIX can't be downloaded, the bot estimates fear from SXR8's recent swings, and if that fails too it assumes danger and stops entering.
- **Sizes use the whole IBKR account.** "10% per position" and the -2% circuit breaker are measured on the account's total value, including ETFs you hold yourself. A separate account for the bot keeps the numbers clean.
- **The dashboard shows example data**, not your live trades.

---

## Best practices

1. **Daily loss circuit breaker** — per-trade stops don't protect you from ten losses in a row.
2. **Fees and slippage in backtests** — ignoring them is the most common way backtests mislead. The backtest assumes Kraken's 0.80% taker fee by default; the demo run on random data *loses* 2.31% with it. Use `--fee 0.004` for maker fees, or `--fee 0.0014` for IBKR's €1.40 per €1,000 order.
3. **Know your edge after fees** — see [What fees do to the 1% target](#what-fees-do-to-the-1-target).
4. **Exits at the broker** — the ETF bot's take profits and stops live at IBKR, so a crash can't leave a position unprotected.
5. **Kill switch** — `python3 etf_bot.py --kill` cancels the ETF bot's orders and sells its positions (yours are left alone). `python3 crypto_bot.py --kill` cancels open Kraken orders and sells the positions the crypto bot saved. Stop the running bot first.
6. **Trade journal** — every trade goes to `trade_journal.csv`, for taxes and honest review.
7. **Fail-safe defaults** — if the fear gauge can't be read, the ETF bot assumes danger and stops entering.
8. **Limit orders** — cheaper fees and less slippage on entries.
9. **Paper trade 90 days** — both bots default to `PAPER=true`.
10. **Avoid overfitting** — tuning settings until the backtest looks perfect fits noise, not markets. Test on data the strategy hasn't seen.
11. **Withdraw permission off** — trading keys should never be able to move money out.
12. **Separate the bot's money** — the bot leaves your own ETF holdings alone, but the simplest setup is an IBKR account (or sub-account) used only by the bot.
13. **Alerting** — set `NOTIFY_URL` so the broker check and freeze restarts reach your phone. A silently stuck bot is the worst case.
14. **Check the broker, not just the bot** — run `reconcile.py` daily (Docker does it for you).

---

## Outside the EU: Alpaca version

If you live **outside the EU/EEA** (for example in the US) and can open an Alpaca account, you can run `etf_bot_alpaca.py` instead of the Interactive Brokers bot. It follows the same rules and safety design, but trades the original **US-listed ETFs in USD**: SPY, QQQ, IWM, XLK, XLV and XLE, with SPY as the benchmark.

EU/EEA residents should use the Interactive Brokers bot: Alpaca doesn't open individual accounts there, and EU rules block retail purchases of US-listed ETFs.

### How it differs from the IBKR bot
- **No IB Gateway needed.** It connects straight to Alpaca's API with a key.
- **Exits are placed right after the fill.** Entries are day limit orders. As soon as one fills (even partly), the bot sends a linked take profit and stop (an OCO order, good-till-cancelled) that Alpaca holds for you.
- **Market hours** come from Alpaca's own clock, so US holidays are handled.
- **Pattern Day Trader check:** accounts under $25,000 stop entering after 3 day trades in 5 business days, for as long as Alpaca reports a day-trade count. (In 2026 the SEC approved FINRA's change that removes the PDT rule, with a transition period; once Alpaca stops counting day trades, this check never blocks.)
- Everything else is the same: 10% per position, 2 entries a day, 2-day cooldown, max 4 open, -2% circuit breaker, VIX filter, free Yahoo prices, trade journal, and your own holdings left alone. Its state is saved in `etf_alpaca_state.json`.

### Setup
1. Open an account at alpaca.markets and switch to the **Paper Trading** account (top left of the dashboard).
2. Use the **Trading API** (not the Broker API, which is for companies). In the **API Keys** panel, choose **Generate New Keys**.
3. Copy the **Key** (paper keys start with `PK`, live keys with `AK`) and the **Secret**. The Secret is shown only once.
4. Install the Alpaca library in your venv:
```bash
pip install alpaca-py
```
5. Add the keys to `.env` (the commented-out lines at the bottom of `.env.example`):
```
ALPACA_API_KEY=PKxxxxxxxxxxxxxxxx
ALPACA_SECRET_KEY=your-alpaca-secret
PAPER=true
```
6. Run it:
```bash
python3 etf_bot_alpaca.py
```
Emergency exit for the bot's positions: `python3 etf_bot_alpaca.py --kill`.

The bot refuses to start if `PAPER=true` with a live key, or `PAPER=false` with a paper key.

### Costs
Alpaca charges no commission on US stock and ETF trades for individual accounts (small regulatory fees can apply on sales). With the default +1% / -0.5%, a $1,000 trade wins about +$10 and loses about -$5, so the break-even win rate is about 34%.

### Alpaca troubleshooting
| Error | Cause and fix |
|---|---|
| `PAPER=true but ALPACA_API_KEY is a LIVE key` | Use your paper key (starts with `PK`), or set `PAPER=false` deliberately. |
| `unauthorized` / `forbidden` | Wrong or mistyped key or secret, or the key was regenerated. Create new keys and update `.env`. |
| `ModuleNotFoundError: No module named 'alpaca'` | Run `pip install alpaca-py` with the venv active. |

The Alpaca version is tested against a simulated Alpaca account in `test_bots.py`. Paper trade it first, like the main bots.

---

## Changelog

**v4.3**
- **Bitvavo as a second crypto exchange**, for small accounts: 0.15% maker / 0.25% taker against Kraken's 0.40% / 0.80%. Set `CRYPTO_EXCHANGE=bitvavo`. Kraken stays the default, and the bot's rules are the same on both. The connection lives in `exchanges.py`, which the crypto bot, the scanner and the broker check all use.
- The crypto bot remembers which exchange its positions are on and refuses to start on the other one while positions are open.
- `CRYPTO_FEE_PCT` now defaults to the chosen exchange's fee (0.80% Kraken, 0.25% Bitvavo).
- `scanner.py --market crypto --exchange bitvavo`.
- **Fee calculator** in `docs/`: a spreadsheet of what one trade earns after fees, by exchange and account size, with `FEES.md` explaining every formula. 119 tests.

**v4.2**
- **Docker setup** for running 24/7 on Linux, a Mac or a Synology NAS: one image, a container per bot, IB Gateway in its own container, `restart: unless-stopped`, health checks, and all files in `./data`. Guides: [DOCKER.md](DOCKER.md) and [SYNOLOGY.md](SYNOLOGY.md).
- **Daily broker check** (`reconcile.py`): compares the bots' saved state with Kraken and IBKR and reports missing stops, positions the bot thinks it has but doesn't, and sell orders that could open a short position. Read-only. Optional phone alerts through ntfy.
- **The crypto bot saves its state** (open positions, cooldowns, the day's counters, paper cash) in `crypto_state.json`. Before, a restart made it forget its open positions.
- **Safe shutdown** for all bots: a stop signal (`docker stop`, systemd, Ctrl+C) lets the current step finish, then the bot saves and exits.
- **Heartbeat and freeze watchdog:** each bot writes a heartbeat every loop; with `WATCHDOG_SEC` set (Docker sets 20 minutes), a bot whose loop is stuck exits so it gets restarted.
- **Kraken fees corrected** to the schedule in force since 9 July 2026 (0.40% maker / 0.80% taker at the lowest tier, up from 0.16% / 0.26%). Paper fills, the backtest default and the README tables use the new fee; `CRYPTO_FEE_PCT` sets it. The crypto bot warns at startup when fees eat the take profit, which they do with the default +1%.
- `crypto_bot.py --kill` now also sells the positions the bot saved, not only cancels orders.
- Log files rotate at 5 MB (3 old files kept), so they can't fill a disk.
- New section: [How much money you need](#how-much-money-you-need). 101 tests.

**v4.1**
- README reorganised for an open project: the EU setup (Kraken + Interactive Brokers) comes first, and an Alpaca version for users outside the EU is described at the end.
- `etf_bot_alpaca.py` added: the ETF bot for Alpaca and US-listed ETFs, with the same rules and safety design as the IBKR bot. 81 tests.

**v4.0**
- **ETF bot moved from Alpaca to Interactive Brokers**, since Alpaca's individual trading API isn't available in Slovakia.
- **US ETFs replaced by their EU (UCITS) versions on Xetra in EUR**: SXR8, SXRV, ZPRR, QDVE, QDVG, QDVF. EU retail investors can't buy US-listed ETFs.
- Entries are bracket orders: take profit and stop are held at IBKR good-till-cancelled.
- The ETF bot saves its cooldowns, start equity and positions in `etf_state.json`, and never touches ETFs you hold yourself.
- The ETF bot now also has the 2-entries-a-day limit, matching the crypto bot. Before, it could open four positions in one scan.
- Fixed: the VIX "halve positions" rule used to halve again every 10 minutes. It now halves once a day per ETF and replaces the exits for the remaining shares.
- Pattern Day Trader guard removed (doesn't apply to IBKR's EU accounts).
- Crypto bot trades **EUR pairs** by default (`QUOTE_CURRENCY`).
- Crypto bot live mode now checks that each order really filled, and rounds prices and sizes to what Kraken accepts. Before, it assumed every order filled, and some prices would have been rejected.
- Take profit and stop loss are configurable per bot in `.env`.
- Stock scanner uses free Yahoo data and EU ETFs; no keys needed.
- `requirements.txt` added. Python 3.11+ required. 75 tests, including full passes of the ETF bot against a simulated IB Gateway.
- **Update your `.env`:** the Alpaca lines are gone; copy the new settings from `.env.example`.

**v3.1**
- Separate key variables for Kraken and Alpaca.
- Real crypto paper mode: with `PAPER=true` it simulates fills and sends nothing to Kraken.
- The crypto bot checks the Kraken key at startup.
- Mac instructions: zsh comment setting, Homebrew Python, one-command-at-a-time verification.

**v3.0**
- `crypto_bot.py` replaces `sol_bot.py`: scans the top 30 pairs and trades only 5/5 signals, with a global cap of 3 positions and a liquidity filter.
- Rebuilt multi-pair dashboard.

---

## Disclaimer

Not financial advice. Backtests are simulations; live markets include outages, partial fills, and regime changes no simulation captures. Never trade money you can't afford to lose.
