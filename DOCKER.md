# Running the bots 24/7 with Docker (Linux and Mac)

Docker runs each bot in its own container that starts by itself, restarts after a crash or a reboot, and keeps all your data in one folder. Use this when you want the bots running all the time on a home server, a spare laptop or a Raspberry Pi. For a Synology NAS, follow [SYNOLOGY.md](SYNOLOGY.md) instead; it uses the same files.

You don't need Docker to try the bots. The plain `python3 crypto_bot.py` setup in the [README](README.md) works the same. Docker only makes running them unattended easier.

## Contents
1. [What you get](#what-you-get)
2. [Before you start](#before-you-start)
3. [Install Docker](#install-docker)
4. [Set up the project](#set-up-the-project)
5. [Start the bots](#start-the-bots)
6. [IB Gateway in Docker](#ib-gateway-in-docker)
7. [Everyday commands](#everyday-commands)
8. [Moving from your laptop to a server](#moving-from-your-laptop-to-a-server)
9. [Phone alerts](#phone-alerts)
10. [Security](#security)
11. [Troubleshooting](#troubleshooting)

---

## What you get

| Container | What it does | Turned on by |
|---|---|---|
| `crypto-bot` | The crypto bot, on Kraken or Bitvavo (`CRYPTO_EXCHANGE`) | `COMPOSE_PROFILES` contains `crypto` |
| `ib-gateway` | Interactive Brokers' IB Gateway, logged in for you | `COMPOSE_PROFILES` contains `etf` |
| `etf-bot` | The IBKR ETF bot, talking to `ib-gateway` | `COMPOSE_PROFILES` contains `etf` |
| `reconcile` | The daily broker check (read-only, never trades) | always |

- **Restarts by itself.** After a crash, a reboot or a power cut, Docker starts each bot again. The crypto bot reloads its open positions from `data/crypto_state.json`; the ETF bot's exits sit at IBKR the whole time.
- **Restarts when frozen, too.** Each bot writes a heartbeat every loop. If its loop stalls for 20 minutes (a hung network call, for example), the bot exits on purpose and Docker starts a fresh one. `docker compose ps` shows each bot as `healthy` or `unhealthy`.
- **Stops safely.** `docker compose stop` sends a stop signal. The bot finishes the step it's on (an order is never cut off half-way), saves its state and exits. It has up to 60 seconds.
- **Your data stays put.** State, the trade journal, logs and broker-check reports go to `./data`. Rebuilding or updating never touches it, and secrets in `.env` are never copied into the image.

## Before you start

- **Paper first.** Keep `PAPER=true` and `TRADING_MODE=paper` until paper trading has looked good for a long time.
- **Only one copy of each bot, ever.** Two crypto bots on the same Kraken key, or two ETF bots on the same IBKR account, would each place every trade, so you'd trade twice. If the bots run on your laptop, stop them there before starting them in Docker.
- **A machine that stays on.** A Mac that goes to sleep stops its containers too. For 24/7, use a Linux box, a Raspberry Pi 4/5 or a NAS.

## Install Docker

**Linux (Ubuntu, Debian, Raspberry Pi OS):**
```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```
Log out and back in, then check: `docker run --rm hello-world` should print "Hello from Docker!". `docker compose version` should print a version (Compose comes with Docker).

**Mac:** install **Docker Desktop** from docker.com (pick Apple Silicon or Intel), open it once, and wait until it says it's running. Then check `docker compose version` in Terminal. To keep a Mac running, see "Keep the Mac awake" in the README; a server is the better home for 24/7.

## Set up the project

**1. Get the code** (skip if you already have it):
```bash
cd ~
git clone https://github.com/YOUR_USERNAME/trading-bots.git
cd trading-bots
```

**2. Create the data folder and your settings:**
```bash
mkdir -p data
cp .env.example .env
chmod 600 .env
```
Create `data` yourself before the first start. If Docker creates it, it belongs to root and the bots can't write to it.

**3. Edit `.env`** (`nano .env` on Linux, `open -e .env` on Mac). Besides the usual settings from the README, set the Docker ones:

| Setting | What to put |
|---|---|
| `COMPOSE_PROFILES` | `crypto` for the crypto bot only, `etf` for the ETF bot only, `crypto,etf` for both |
| `PUID`, `PGID` | Your user and group id: run `id -u` and `id -g`. On a Mac with Docker Desktop, the defaults (1000) are fine |
| `TWS_USERID`, `TWS_PASSWORD` | Your IBKR **paper** username and password (only if you run the ETF bot) |
| `TRADING_MODE`, `IB_DOCKER_PORT` | `paper` and `4004` for paper; `live` and `4003` for live. Change both together |
| `NOTIFY_URL` | Optional phone alerts, see [Phone alerts](#phone-alerts) |

Leave `IB_HOST` and `IB_PORT` as they are; Docker sets the right ones.

## Start the bots

```bash
docker compose up -d --build
```
The first build downloads Python and the libraries and takes a few minutes. Then check:
```bash
docker compose ps
```
After a minute or two each bot should show `Up … (healthy)`. Watch a bot's log live (Ctrl+C stops watching, not the bot):
```bash
docker compose logs -f crypto-bot
```
In paper mode you should see `📄 PAPER MODE`, the rules line, and the fee line. If the bot prints a `💸` fee warning, read [What fees do to the 1% target](README.md#what-fees-do-to-the-1-target) before going live.

Run the tests inside the image once, to be sure the build is good:
```bash
docker compose run --rm --no-deps reconcile python -m pytest /app/test_bots.py -q
```
It should end with `119 passed`.

## IB Gateway in Docker

The `ib-gateway` container runs IB Gateway with IBC, a tool that types in your login and restarts the Gateway every night at `IB_AUTO_RESTART_TIME` (default 11:45 PM, `IB_TIME_ZONE` Europe/Bratislava). The image is a community project, [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker), not made by Interactive Brokers.

- **Paper account:** no phone approval needed. Put the paper username and password in `.env`. The ETF bot connects to `ib-gateway:4004` and logs `Connected to IBKR account DU… (PAPER)`.
- **Live account:** IBKR asks you to approve the login in the **IBKR Mobile** app, roughly once a week and after a full restart. Keep your phone nearby when you first switch to live, and after each Sunday's IBKR maintenance. If you don't approve in time, the container restarts and asks again.
- **The bot checks the account type.** If `PAPER=true` but the Gateway is logged in to a live account (or the other way round), the ETF bot refuses to trade and says so. That protects you if `TRADING_MODE` and `PAPER` don't match.
- **Seeing the Gateway's screen:** set `VNC_SERVER_PASSWORD` in `.env`, uncomment the `ports` lines under `ib-gateway` in `docker-compose.yml`, run `docker compose up -d`, and connect a VNC viewer to `localhost:5900` on that machine. Close it again when you're done.
- Check the Gateway's log with `docker compose logs -f ib-gateway`.

## Everyday commands

Run these in the `trading-bots` folder.

| To… | Run |
|---|---|
| See what's running and healthy | `docker compose ps` |
| Follow a bot's log | `docker compose logs -f crypto-bot` (or `etf-bot`, `reconcile`, `ib-gateway`) |
| Stop everything safely | `docker compose stop` |
| Start again | `docker compose start` |
| Restart one bot (after changing `.env`) | `docker compose up -d crypto-bot` |
| Run the broker check now | `docker compose exec reconcile python /app/reconcile.py` |
| Update to a new version | `git pull` then `docker compose up -d --build` |
| Remove the containers (data stays) | `docker compose down` |

**Kill switch.** Stop the running bot first, so there's never a second copy:
```bash
docker compose stop crypto-bot
docker compose run --rm crypto-bot python /app/crypto_bot.py --kill
```
```bash
docker compose stop etf-bot
docker compose run --rm etf-bot python /app/etf_bot.py --kill
```
The crypto kill switch cancels open orders on the bot's exchange and sells the positions the bot saved. The ETF one cancels the bot's orders and sells only the bot's own positions. Start the bot again later with `docker compose start crypto-bot`.

**Your files** are in `data/`: `trade_journal.csv` (every trade, keep it for taxes), `reconcile_report.txt` (every broker check), `*_state.json` (what the bots remember), `*.log` (bot logs, rotated at 5 MB).

## Moving from your laptop to a server

1. On the laptop, stop the bots (Ctrl+C) and wait until each says it stopped.
2. Copy `crypto_state.json`, `etf_state.json` and `trade_journal.csv` into the server's `trading-bots/data/` folder, and copy your `.env`.
3. On the server, `docker compose up -d --build`.
4. Run the broker check: `docker compose exec reconcile python /app/reconcile.py`. It should say `all good`.

## Phone alerts

The broker check (and a bot restarting after a freeze) can send a message to your phone for free with **ntfy**:

1. Install the **ntfy** app (Android or iPhone) and subscribe to a topic with a long, random name, such as `my-bots-k3j9x2q7`. Anyone who knows the name can read the messages, so don't use something guessable.
2. In `.env`, set `NOTIFY_URL=https://ntfy.sh/my-bots-k3j9x2q7`.
3. `docker compose up -d` to apply it.

Test it: `docker compose exec reconcile python -c "import ops; print(ops.notify('test from the bots'))"` should print `True`, and the message should arrive.

## Security

- **No ports are opened.** IB Gateway is reachable only from the other containers. Anyone who can reach its API port can trade your account, so never publish ports 4001–4004 or forward them on your router.
- **`.env` now holds your IBKR password** when you use the `ib-gateway` container. Keep it at `chmod 600`, never commit it (it's in `.gitignore`), and use the paper login until you go live.
- **Kraken and Bitvavo keys without Withdraw permission,** as always.
- Don't expose the machine running the bots to the internet. For remote access, use a VPN such as Tailscale, not port forwarding.

## Troubleshooting

| You see | What to do |
|---|---|
| `PermissionError: … '/app/data/…'` | `data` belongs to someone else. Run `sudo chown -R $(id -u):$(id -g) data` and check `PUID`/`PGID` in `.env`. |
| `env file … .env not found` | Run the command inside the `trading-bots` folder, and create `.env` from `.env.example`. |
| `no service selected` / only `reconcile` starts | `COMPOSE_PROFILES` in `.env` is empty or misspelled. Use `crypto`, `etf` or `crypto,etf`. |
| A bot shows `unhealthy` | Look at its log (`docker compose logs --tail 100 crypto-bot`). It's often a network or broker problem; the bot keeps retrying. |
| `Can't reach IB Gateway at ib-gateway:4004` | The Gateway is still logging in (give it 2 minutes), the login failed (see `docker compose logs ib-gateway`), or `IB_DOCKER_PORT` doesn't match `TRADING_MODE`. |
| `PAPER=true but … live account` (or the reverse) | `PAPER` and `TRADING_MODE` disagree. Make them match. |
| Login never completes on a live account | Approve it in IBKR Mobile. If you missed it, the container retries. |
| Broker check says `ERROR … bot thinks it holds …` | The bot's saved state and the broker disagree. Read the message: it says what to fix. Don't start a second bot to "fix" it. |
| Build fails on a Raspberry Pi | Use a 64-bit OS (Raspberry Pi OS 64-bit). 32-bit systems aren't supported by the libraries. |
