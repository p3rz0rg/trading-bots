# RUNBOOK — Day-to-Day Operation

Short operating guide. Full setup instructions are in README.md. Running in Docker or on a Synology NAS? See the "Docker" notes in each section, and DOCKER.md / SYNOLOGY.md.

Using the Alpaca version (outside the EU)? Everything below applies, with `etf_bot_alpaca.py` in place of `etf_bot.py` and no IB Gateway step.

## What's automatic
Once a bot is running: fetching prices, checking signals, entries, take profits, stops, cooldowns, the 10% position cap, the 2-entries-a-day limit, the -2% daily circuit breaker, and the trade journal. With systemd (Linux), launchd (Mac) or Docker, the bots also restart after crashes and reboots, and the ETF bot reconnects after IB Gateway restarts. Docker also restarts a bot whose loop is frozen, logs into IB Gateway for you, and runs the daily broker check.

The ETF bot's take profits and stops are held at Interactive Brokers, so they work even when the bot is off. The crypto bot's exits only happen while it's running; it saves its positions in `crypto_state.json` and picks them up when it starts again.

## What's manual
First-time setup, logging into IB Gateway when IBKR asks, starting the bots, restarting after code or `.env` changes, the weekly journal review, and the decision to go live. The scanner never trades on its own.

## Starting a session
1. Start **IB Gateway** and log in (paper login while testing). Skip this if you only run the crypto bot.
2. In a terminal:
```bash
cd ~/trading-bots
source venv/bin/activate
python3 test_bots.py
```
Tests must end with `Ran 119 tests ... OK`. Then start each bot in its own terminal:
```bash
python3 crypto_bot.py
```
```bash
python3 etf_bot.py
```
Check that the first log lines say `PAPER` unless you've deliberately gone live, and that the ETF bot says `Connected to IBKR account DU…` (DU = paper). If the crypto bot prints a `💸` fee warning, it isn't ready for real money with those settings.

**Docker:** `docker compose up -d` (with `sudo` on a NAS), then `docker compose ps`: every bot should be `(healthy)`.

## Daily (2 minutes)
- Is IB Gateway still logged in? If IBKR logged it out, log in again; the ETF bot reconnects on its own.
- Linux: `sudo systemctl status cryptobot etfbot`
- Mac: `launchctl list | grep bot`
- Check the latest log lines for errors: `tail -n 30 crypto_bot.log` and `tail -n 30 etf_bot.log`
- Read the latest broker check: `tail -n 20 reconcile_report.txt` (Docker: `data/reconcile_report.txt`). It should say `all good`. Without Docker, run `python3 reconcile.py` (or set up the cron job from the README).
- Docker: `docker compose ps` shows every bot `(healthy)`.

## Weekly (15 minutes)
Open `trade_journal.csv`. Compare the win rate, and the number of stops versus take profits, with the break-even rates in the README ("What fees do to the 1% target"). If reality differs a lot, pause and investigate. Don't change settings while a bot is running.

## Emergency
- Stop a bot: Ctrl+C, or `sudo systemctl stop cryptobot` (Linux), or `launchctl unload ~/Library/LaunchAgents/com.cryptobot.plist` (Mac).
- ETF bot: `python3 etf_bot.py --kill` cancels the bot's orders at IBKR and sells the bot's positions at market. ETFs you hold yourself are not touched.
- Stopping the ETF bot does **not** cancel its take profits and stops at IBKR. To remove them, use `--kill`, or cancel them in IB Gateway, TWS or the IBKR app.
- Crypto in live mode: stop the bot, then `python3 crypto_bot.py --kill` cancels open orders and sells the positions the bot saved. Check your balances on Kraken or Bitvavo afterwards.
- Docker: stop the bot first, then run the kill switch in a one-off container, e.g. `docker compose stop crypto-bot && docker compose run --rm crypto-bot python /app/crypto_bot.py --kill` (see DOCKER.md).
- Never start a second copy of a bot to "fix" something: two copies trade twice.

## Going live (only after 90 days of paper trading)
`PAPER` switches both bots. To take only one bot live, leave `PAPER=true` and set `ETF_PAPER=false` or `CRYPTO_PAPER=false` instead.
1. **ETF bot:** log into IB Gateway with your **live** username, and set `IB_PORT=4001` and `ETF_PAPER=false` in `.env`. Docker: set `TWS_USERID`/`TWS_PASSWORD` to the live login, `TRADING_MODE=live`, `IB_DOCKER_PORT=4003` and `ETF_PAPER=false`, then `docker compose up -d`, and approve the login in IBKR Mobile.
2. **Crypto bot:** only once the fee check passes (README, "What fees do to the 1% target"): add the keys for your exchange (Kraken, or Bitvavo with `CRYPTO_EXCHANGE=bitvavo`) and set `CRYPTO_PAPER=false`. Never switch exchange while the bot has open positions.
3. Start with a small amount.
4. Restart the bots and confirm the logs say `LIVE`, and the ETF bot shows your live account number (starting with `U`).

Golden rule: if you don't understand why the bot did something, stop it first and investigate second.
