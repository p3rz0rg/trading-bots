# Running the bots on a Synology NAS

A Synology NAS is a good home for the bots: it's on day and night, uses little power and restarts on its own after a power cut. This guide uses the same Docker files as [DOCKER.md](DOCKER.md); read its "What you get" and "Before you start" sections first. They take two minutes.

## Contents
1. [Which NAS works](#which-nas-works)
2. [Prepare DSM](#prepare-dsm)
3. [Put the files on the NAS](#put-the-files-on-the-nas)
4. [Create your settings](#create-your-settings)
5. [Start the bots](#start-the-bots)
6. [Check on them](#check-on-them)
7. [Updates](#updates)
8. [Backups](#backups)
9. [Keep it safe](#keep-it-safe)
10. [Troubleshooting](#troubleshooting)

---

## Which NAS works

- You need **Container Manager**, Synology's Docker app, on **DSM 7.2 or newer**. Not every model can run it: look up your model on Synology's website under *Applications → Container Manager*. Most "Plus" (+) models can; many "j" and "value" models can't.
- **Memory:** the crypto bot and the broker check are small. **IB Gateway** is a Java app; budget about 1 GB of memory for it. A NAS with 4 GB or more is comfortable for everything; with 2 GB, run the crypto bot only, or add memory.
- **Container Manager 24.0.2 or newer** supports the `docker compose` command over SSH, which this guide uses. Update it in Package Center if it's older.

## Prepare DSM

Do these once, in DSM's web interface:

1. **Package Center** → install **Container Manager**. It creates a shared folder called `docker`.
2. **Control Panel → Terminal & SNMP** → tick **Enable SSH service** (port 22) → Apply. Only users in the `administrators` group can log in over SSH.
3. Turn on **2-factor authentication** for your DSM account (click your user icon at the top right → **Personal** → **Security**). The NAS will hold your trading settings.

## Put the files on the NAS

1. On GitHub, open your `trading-bots` repository and choose **Code → Download ZIP**.
2. In DSM, open **File Station**, go into the `docker` shared folder, and upload the ZIP.
3. Right-click the ZIP → **Extract** → **Extract here**. Rename the extracted folder to `trading-bots` if it's called something like `trading-bots-master`.
4. Inside `trading-bots`, create a new folder called **`data`** (File Station → Create → Create folder). Create it yourself: if Docker creates it, the bots can't write to it.

The folder is now `/volume1/docker/trading-bots` on the NAS (on some systems `volume2` and so on; File Station shows the real path under the folder's Properties).

## Create your settings

**1. Find your user id.** Open a terminal on your computer (Terminal on Mac; PowerShell on Windows) and log in to the NAS, using your DSM username and the NAS's address:
```bash
ssh yourname@192.168.1.50
```
Then run:
```bash
id
```
It prints something like `uid=1026(yourname) gid=100(users)`. Note the two numbers. Stay logged in.

**2. Make your `.env`.** On your computer, copy `.env.example` to a new file named `.env` and edit it (see "Your .env file" in the README, and the Docker settings in [DOCKER.md](DOCKER.md#set-up-the-project)). For the NAS, set:
```
COMPOSE_PROFILES=crypto
PUID=1026
PGID=100
```
Use `crypto`, `etf` or `crypto,etf` for `COMPOSE_PROFILES`, and your own two numbers from step 1 for `PUID` and `PGID`.
Upload `.env` into `/docker/trading-bots` with File Station. (Mac users: Finder hides files starting with a dot. Press Cmd+Shift+. to show them. File Station shows them anyway.)

**3. Lock `.env` down.** It holds your Kraken keys and, if you use the ETF bot, your IBKR login. In the SSH window:
```bash
cd /volume1/docker/trading-bots
chmod 600 .env
```

## Start the bots

Still in the SSH window, in `/volume1/docker/trading-bots`:
```bash
sudo docker compose up -d --build
```
`sudo` asks for your DSM password. The first build downloads Python and the libraries and takes several minutes on a NAS.

Then:
```bash
sudo docker compose ps
```
After a few minutes every bot should show `Up … (healthy)`. Run the tests once inside the image:
```bash
sudo docker compose run --rm --no-deps reconcile python -m pytest /app/test_bots.py -q
```
It should end with `119 passed`. You can now close the SSH window; the bots keep running.

If `sudo: docker: command not found` appears, use the full path: `sudo /usr/local/bin/docker compose up -d --build`.

## Check on them

**In DSM:** open **Container Manager → Container**. You'll see `crypto-bot`, `reconcile` and, with the ETF bot, `ib-gateway` and `etf-bot`. The status shows **Healthy** or **Unhealthy**. Select a container → **Details → Log** to read its log.

**Files:** in File Station, `/docker/trading-bots/data` holds `trade_journal.csv`, `reconcile_report.txt`, the state files and the logs. You can download them to your computer at any time.

**Alerts:** set `NOTIFY_URL` (see [Phone alerts](DOCKER.md#phone-alerts)) so the daily broker check messages you when something's off. On a NAS you won't otherwise notice a problem.

**Everyday commands** are the same as in [DOCKER.md](DOCKER.md#everyday-commands); log in over SSH, `cd /volume1/docker/trading-bots`, and put `sudo` in front, for example `sudo docker compose stop` or `sudo docker compose logs -f crypto-bot`. Stop and start from Container Manager works too, but use SSH for `--build` and the kill switch.

**After a reboot or power cut,** DSM starts Container Manager, which starts the bots again (`restart: unless-stopped`). The crypto bot reloads its positions; the ETF bot's exits stayed at IBKR. The live IBKR login may need approving in IBKR Mobile again.

## Updates

1. Download the new ZIP from GitHub and extract it **somewhere else** (not over your folder).
2. Copy the new code files (`*.py`, `Dockerfile`, `docker-compose.yml`, `requirements.txt`, the `.md` files) into `/docker/trading-bots`, replacing the old ones. **Don't** replace `.env` or the `data` folder.
3. Check `.env.example` for new settings and add them to your `.env`.
4. In SSH: `cd /volume1/docker/trading-bots && sudo docker compose up -d --build`.

## Backups

The important file is `data/trade_journal.csv`: it's your record of every trade, which you need for taxes. Back up the `data` folder with **Hyper Backup** (to a USB disk or a cloud service), or just download the journal now and then. Don't back up `.env` to a place other people can read.

## Keep it safe

- **Don't forward any ports** on your router for the bots, and don't publish IB Gateway's ports. Nothing in this setup needs to be reachable from the internet.
- For remote access to the NAS itself, use Synology's VPN Server or Tailscale rather than opening DSM to the internet.
- Keep DSM and Container Manager updated, and keep 2-factor authentication on.
- **One copy only:** once the bots run on the NAS, don't also run them on your laptop.

## Troubleshooting

| You see | What to do |
|---|---|
| `PermissionError: … '/app/data/…'` | `PUID`/`PGID` in `.env` don't match the owner of `data`. Run `id` again, fix `.env`, then `sudo chown -R 1026:100 data` (your numbers) and `sudo docker compose up -d`. |
| `permission denied … docker.sock` | You left out `sudo`. |
| `unknown shorthand flag` / `docker compose` not found | Container Manager is older than 24.0.2. Update it in Package Center. |
| Containers stop when you close SSH | You started them without `-d`. Run `sudo docker compose up -d`. |
| `ib-gateway` keeps restarting | Wrong IBKR login in `.env`, or (live) the login wasn't approved in IBKR Mobile. See `sudo docker compose logs --tail 50 ib-gateway`. |
| NAS feels slow or memory is full | IB Gateway is the heavy one. Run only `crypto`, or add memory. |
| Anything else | See the Troubleshooting table in [DOCKER.md](DOCKER.md#troubleshooting). |
