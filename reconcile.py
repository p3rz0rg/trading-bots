#!/usr/bin/env python3
"""
reconcile.py — daily check that each bot agrees with its broker.

Most of the expensive bugs in trading bots are silent: the bot thinks it holds
something the broker doesn't (or the other way round), or a position sits there
without its take profit and stop. This compares what the bots saved with what
Kraken and IBKR actually report, and says plainly if anything is off.

It only READS. It never places, changes or cancels an order.

    python3 reconcile.py                 # check once, exit 1 if there's a problem
    python3 reconcile.py --only crypto   # just Kraken (or: --only etf)
    python3 reconcile.py --loop          # every day at RECONCILE_AT (UTC), for Docker

Results are printed, appended to reconcile_report.txt, and, if NOTIFY_URL is set,
problems are sent to your phone.

What it checks
  Kraken (crypto_state.json vs. your Kraken balances)
    ERROR  the bot thinks it holds more of a coin than Kraken shows
    INFO   Kraken shows more than the bot holds (usually coins you bought yourself)
  IBKR (etf_state.json vs. positions and open orders at IBKR)
    ERROR  a bot position has no stop loss at IBKR, or more shares are for sale
           than are held (if filled, that would open a short position)
    ERROR  sell orders for an ETF the bot holds none of
    WARN   a bot position has no take profit at IBKR
    INFO   ETFs you hold yourself (left alone), positions the bot will forget
"""
import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

import etf_logic as L
import ops

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("reconcile")

REPORT_FILE = "reconcile_report.txt"
BOT_NAME = "reconcile"
TOLERANCE = 0.005          # 0.5%: rounding and fees taken in the coin itself
STOP_TYPES = {"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"}


def finding(level: str, bot: str, symbol: str, message: str) -> dict:
    return {"level": level, "bot": bot, "symbol": symbol, "message": message}


# ── Kraken ──────────────────────────────────────────────────
def asset_balance(balances: dict, base: str) -> float | None:
    """Kraken balance of one asset. Kraken names some assets two ways (XXBT / XBT)
    and shows flexible-earn balances with a .F suffix; all of them count.
    None if the asset doesn't appear at all."""
    if not base:
        return None
    names = {base}
    if len(base) == 4 and base[0] in "XZ":
        names.add(base[1:])                 # XXBT -> XBT, XETH -> ETH
    names |= {f"{n}.F" for n in list(names)}
    found = [float(balances[k]) for k in balances if k in names]
    return sum(found) if found else None


def check_crypto(positions: dict, balances: dict, tol: float = TOLERANCE) -> list[dict]:
    out = []
    for pair, pos in positions.items():
        qty = float(pos.get("qty", 0))
        held = asset_balance(balances, pos.get("base", ""))
        if held is None:
            if not pos.get("base"):
                out.append(finding("WARN", "crypto", pair,
                                   "saved without its asset name (older version); check it on Kraken by hand"))
            else:
                out.append(finding("ERROR", "crypto", pair,
                                   f"bot holds {qty:g}, but Kraken shows no {pos['base']} at all"))
            continue
        if held < qty * (1 - tol):
            out.append(finding("ERROR", "crypto", pair,
                               f"bot thinks it holds {qty:g}, Kraken shows {held:g}. The bot would try to "
                               "sell coins that aren't there. Fix crypto_state.json or sell by hand."))
        elif held > qty * (1 + tol):
            out.append(finding("INFO", "crypto", pair,
                               f"Kraken shows {held:g}, the bot manages {qty:g} (the rest is probably yours)"))
        else:
            out.append(finding("OK", "crypto", pair, f"{qty:g} held, matches Kraken"))
    return out


def run_crypto_check() -> list[dict]:
    state_file = "crypto_state.json"
    paper = os.getenv("CRYPTO_PAPER", os.getenv("PAPER", "true")).lower() == "true"
    state = ops.load_json(state_file, {"positions": {}})
    positions = state.get("positions") or {}
    if paper:
        return [finding("INFO", "crypto", "-",
                        f"paper mode: {len(positions)} simulated position(s), nothing at Kraken to compare")]
    import krakenex
    api = krakenex.API()
    api.key = (os.getenv("KRAKEN_API_KEY") or "").strip()
    api.secret = (os.getenv("KRAKEN_SECRET_KEY") or "").strip()
    if not api.key or not api.secret:
        return [finding("ERROR", "crypto", "-", "KRAKEN_API_KEY / KRAKEN_SECRET_KEY missing from .env")]
    result = api.query_private("Balance")
    if result.get("error"):
        return [finding("ERROR", "crypto", "-", f"Kraken refused the balance request: {result['error']}")]
    found = check_crypto(positions, result.get("result", {}))
    if not positions:
        found.append(finding("OK", "crypto", "-", "bot holds no positions"))
    return found


# ── IBKR ────────────────────────────────────────────────────
def check_ibkr(managed: list, positions: dict, orders: dict, universe=L.UNIVERSE) -> list[dict]:
    """positions: symbol -> shares held. orders: symbol -> [(action, orderType, qty)]."""
    out = []
    for sym in universe:
        held = positions.get(sym, 0)
        sells = [(t, q) for a, t, q in orders.get(sym, []) if a == "SELL"]
        buys = [q for a, _t, q in orders.get(sym, []) if a == "BUY"]
        stop_qty = sum(q for t, q in sells if t in STOP_TYPES)
        tp_qty = sum(q for t, q in sells if t == "LMT")
        mine = sym in managed

        if held <= 0:
            if sells:
                level = "ERROR" if mine else "WARN"
                out.append(finding(level, "etf", sym,
                                   f"{len(sells)} sell order(s) at IBKR but no shares held. If one fills it opens "
                                   "a short position. Cancel it in Client Portal unless you placed it on purpose."))
            elif mine and not buys:
                out.append(finding("INFO", "etf", sym, "sold out; the bot will forget it on its next pass"))
            continue
        if not mine:
            out.append(finding("INFO", "etf", sym, f"{held:g} shares held by you, not the bot (left alone)"))
            continue
        if stop_qty < held:
            out.append(finding("ERROR", "etf", sym,
                               f"{held:g} shares but a stop loss covers only {stop_qty:g}. The bot adds missing "
                               "exits while Xetra is open; if this stays, check the bot's log."))
        if tp_qty < held:
            out.append(finding("WARN", "etf", sym, f"{held:g} shares but a take profit covers only {tp_qty:g}"))
        if stop_qty > held or tp_qty > held:
            out.append(finding("ERROR", "etf", sym,
                               f"more shares for sale ({max(stop_qty, tp_qty):g}) than held ({held:g}). "
                               "If filled, that opens a short position. Cancel the extra order in Client Portal."))
        if stop_qty == held and tp_qty == held:
            out.append(finding("OK", "etf", sym, f"{held:g} shares, take profit and stop in place"))
    return out


def run_etf_check() -> list[dict]:
    state = L.load_state("etf_state.json")
    try:
        from ib_async import IB
    except ImportError:
        return [finding("ERROR", "etf", "-", "ib_async is not installed (pip install -r requirements.txt)")]
    ib = IB()
    host = os.getenv("IB_HOST", "127.0.0.1")
    port = int(os.getenv("IB_PORT", "4002"))
    client_id = int(os.getenv("IB_CLIENT_ID", "11")) + 50     # never the bot's own id
    try:
        ib.connect(host, port, clientId=client_id, timeout=20, readonly=True)
    except Exception as e:
        return [finding("WARN", "etf", "-", f"couldn't reach IB Gateway at {host}:{port} ({e}); ETF check skipped")]
    try:
        ib.reqAllOpenOrders()          # orders from every client, including the bot's
        ib.sleep(2)
        positions = {}
        for p in ib.positions():
            q = float(str(p.position))
            if q > 0:
                positions[p.contract.symbol] = positions.get(p.contract.symbol, 0) + q
        orders: dict = {}
        for t in ib.openTrades():
            o = t.order
            orders.setdefault(t.contract.symbol, []).append(
                (o.action, o.orderType, float(str(o.totalQuantity))))
        found = check_ibkr(state["managed"], positions, orders)
        if not found:
            found.append(finding("OK", "etf", "-", "bot holds no positions and has no open orders"))
        return found
    finally:
        ib.disconnect()


# ── Report ──────────────────────────────────────────────────
def format_report(findings: list[dict], when: datetime) -> str:
    problems = [f for f in findings if f["level"] in ("ERROR", "WARN")]
    head = (f"=== Broker check {when:%Y-%m-%d %H:%M} UTC: "
            + ("all good" if not problems else f"{len(problems)} problem(s)") + " ===")
    icon = {"ERROR": "❌", "WARN": "⚠️ ", "INFO": "ℹ️ ", "OK": "✅"}
    lines = [head]
    for f in sorted(findings, key=lambda f: ("ERROR", "WARN", "INFO", "OK").index(f["level"])):
        lines.append(f"{icon[f['level']]} [{f['bot']}] {f['symbol']}: {f['message']}")
    return "\n".join(lines) + "\n"


def check_once(only: str | None = None) -> tuple[list[dict], str]:
    # Which bots to check: RECONCILE_BOTS, else the Docker profiles in use, else both.
    names = os.getenv("RECONCILE_BOTS") or os.getenv("COMPOSE_PROFILES") or "crypto,etf"
    bots = [only] if only else [b.strip() for b in names.split(",") if b.strip() in ("crypto", "etf")]
    findings = []
    for b in bots:
        runner = {"crypto": run_crypto_check, "etf": run_etf_check}.get(b)
        if runner is None:
            findings.append(finding("WARN", b, "-", "unknown bot name (use crypto or etf)"))
            continue
        try:
            findings += runner()
        except Exception as e:
            findings.append(finding("ERROR", b, "-", f"check failed: {e}"))
    report = format_report(findings, datetime.now(timezone.utc))
    print(report, end="")
    try:
        with open(REPORT_FILE, "a") as f:
            f.write(report + "\n")
    except OSError as e:
        log.warning(f"Could not write {REPORT_FILE}: {e}")
    bad = [f for f in findings if f["level"] in ("ERROR", "WARN")]
    if bad:
        ops.notify("\n".join(f"[{f['bot']}] {f['symbol']}: {f['message']}" for f in bad)[:3500],
                   title=f"Broker check: {len(bad)} problem(s)")
    return findings, report


def next_run(now: datetime, at: str) -> datetime:
    """Next time it's `at` (HH:MM, UTC) after `now`."""
    try:
        h, m = (int(x) for x in at.split(":"))
        assert 0 <= h < 24 and 0 <= m < 60
    except (ValueError, AssertionError):
        h, m = 21, 0
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def loop(stopper: ops.Stopper):
    at = os.getenv("RECONCILE_AT", "21:00")
    log.info(f"Broker check runs now, then every day at {at} UTC")
    check_once()
    while not stopper.stopping:
        ops.beat(BOT_NAME)
        target = next_run(datetime.now(timezone.utc), at)
        wait = (target - datetime.now(timezone.utc)).total_seconds()
        if stopper.wait(wait, beat=lambda: ops.beat(BOT_NAME)):
            break
        check_once()
    log.info("Broker check stopped.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Compare the bots' saved state with the brokers")
    ap.add_argument("--only", choices=["crypto", "etf"])
    ap.add_argument("--loop", action="store_true", help="run daily at RECONCILE_AT (UTC)")
    args = ap.parse_args(argv)
    if args.loop:
        ops.beat(BOT_NAME)
        loop(ops.Stopper().install())
        return 0
    findings, _ = check_once(args.only)
    return 1 if any(f["level"] == "ERROR" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
