#!/usr/bin/env python3
"""
crypto_bot.py — Multi-pair crypto bot for Kraken
──────────────────────────────────────────────────
"The professional middle ground": wider opportunity set, same discipline.

  • Scans the top 30 pairs by 24h volume, quoted in EUR by default
    (QUOTE_CURRENCY in .env — EUR suits a Slovak bank account; USD also works)
  • Only enters candidates scoring 5/5 (ALL conditions — never partial signals)
  • Global cap: max 3 open positions across ALL pairs
  • Liquidity filter: min 5M 24h volume (in the quote currency) AND max 0.2% spread
  • Rule 1: take profit (default +1%, CRYPTO_TAKE_PROFIT_PCT in .env)
  • Rule 2: max 10% of portfolio per position
  • Rule 3: 24h cooldown per pair + max 2 trades/day globally
  • Rule 4: -2% daily loss circuit breaker
  • Live mode checks every order actually filled before counting it
  • Open positions, cooldowns and the day's counters are saved in crypto_state.json,
    so a restart (Docker, a reboot, Ctrl+C) picks up where it left off
  • Safe shutdown: a stop signal lets the current step finish, then saves and exits
  • Trade journal, kill switch (--kill), fail-safe defaults
"""
import base64
import binascii
import csv
import logging
from logging.handlers import RotatingFileHandler
import os
import time
from datetime import datetime, timezone

import krakenex
import pandas as pd
from dotenv import load_dotenv

import ops
import rules
from scanner import _indicators, score_candidate, quote_currency, is_quote_pair, QUOTE_CODES

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[RotatingFileHandler("crypto_bot.log", maxBytes=5_000_000, backupCount=3), logging.StreamHandler()],
)
log = logging.getLogger(__name__)

api = krakenex.API()
api.key    = (os.getenv("KRAKEN_API_KEY") or "").strip()
api.secret = (os.getenv("KRAKEN_SECRET_KEY") or "").strip()

QUOTE        = quote_currency()
TAKE_PROFIT  = rules.parse_pct(os.getenv("CRYPTO_TAKE_PROFIT_PCT"), rules.TAKE_PROFIT_PCT)
STOP_LOSS    = rules.parse_pct(os.getenv("CRYPTO_STOP_LOSS_PCT"), rules.STOP_LOSS_PCT)
# Kraken's fee per side, in percent. Default 0.80 = tier 1 taker since 9 July 2026.
# Used for paper fills and the fee warning; Kraken charges what it charges either way.
FEE          = rules.parse_pct(os.getenv("CRYPTO_FEE_PCT"), rules.KRAKEN_FEE_PCT, low=0.0, high=2.0)


def check_kraken_keys():
    """Fail fast with a clear message instead of a cryptic base64 traceback."""
    if not api.key or not api.secret:
        raise SystemExit("❌ KRAKEN_API_KEY / KRAKEN_SECRET_KEY missing from .env")
    try:
        base64.b64decode(api.secret, validate=True)
    except (binascii.Error, ValueError):
        raise SystemExit(
            "❌ KRAKEN_SECRET_KEY is not a valid Kraken private key.\n"
            "   It should be ~88 characters, often ending in '=='.\n"
            "   Common causes: a different exchange's secret pasted here, a character\n"
            "   missing from the copy, or quotes/spaces around it. Generate a new key on\n"
            "   Kraken (Settings → API) and paste the 'Private Key' value.")


JOURNAL          = "trade_journal.csv"
STATE_FILE       = "crypto_state.json"
BOT_NAME         = "crypto"
SCAN_TOP_N       = 30      # pairs to scan, ranked by 24h volume
KRAKEN_DELAY     = 1.1     # public API throttle (~1 call/sec limit)
CANDLE_INTERVAL  = 240     # 4h candles
SCAN_EVERY_SEC   = 900     # full market rescan every 15 min
MANAGE_EVERY_SEC = 60      # open positions checked every minute
FILL_WAIT_SEC    = 30      # live mode: how long to wait for a limit order to fill

PAIR_INFO: dict = {}       # pair -> {"price_dec", "lot_dec", "ordermin", "base"}

DEFAULT_STATE = {
    "positions": {},          # pair -> {"qty": float, "entry": float, "base": str}
    "last_trade": {},         # pair -> ISO time of the last entry (per-pair cooldown)
    "trades_today": 0,
    "day": None,              # ISO date the counters belong to (UTC)
    "day_start_equity": None,
    "paper_cash": None,       # paper mode only
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def journal(row: dict):
    exists = os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time", "symbol", "side", "qty", "price", "reason"])
        if not exists:
            w.writeheader()
        w.writerow(row)


def load_state() -> dict:
    return ops.load_json(STATE_FILE, DEFAULT_STATE)


def save_state(state: dict) -> None:
    try:
        ops.save_json(STATE_FILE, state)
    except OSError as e:
        log.error(f"Could not save {STATE_FILE}: {e}")


# ── Market data ─────────────────────────────────────────────
def load_pair_info() -> list[str]:
    """Rounding rules and base asset for every tradeable pair in QUOTE."""
    pairs_resp = api.query_public("AssetPairs")
    pairs = []
    for k, v in pairs_resp["result"].items():
        if is_quote_pair(v, QUOTE) and ".d" not in k:
            pairs.append(k)
            PAIR_INFO[k] = {"price_dec": int(v.get("pair_decimals", 2)),
                            "lot_dec": int(v.get("lot_decimals", 8)),
                            "ordermin": float(v.get("ordermin", 0) or 0),
                            "base": v.get("base", "")}
    return pairs


def top_pairs_with_liquidity() -> list[dict]:
    """Top pairs by 24h volume (in QUOTE) that ALSO pass the liquidity filter."""
    pairs = load_pair_info()

    tick = api.query_public("Ticker", {"pair": ",".join(pairs[:200])})
    rows = []
    for pair, t in tick["result"].items():
        price = float(t["c"][0])
        vol   = float(t["v"][1]) * price
        bid, ask = float(t["b"][0]), float(t["a"][0])
        if rules.liquidity_ok(vol, bid, ask):
            rows.append({"pair": pair, "price": price, "vol": vol, "bid": bid, "ask": ask})
    rows.sort(key=lambda r: r["vol"], reverse=True)
    kept = rows[:SCAN_TOP_N]
    log.info(f"Liquidity filter: {len(kept)} tradeable {QUOTE} pairs "
             f"(min {rules.MIN_24H_VOLUME_USD/1e6:.0f}M {QUOTE} volume, max {rules.MAX_SPREAD_PCT*100:.1f}% spread)")
    return kept


def get_candles(pair: str) -> pd.DataFrame:
    ohlc = api.query_public("OHLC", {"pair": pair, "interval": CANDLE_INTERVAL})
    raw = list(ohlc["result"].values())[0]
    df = pd.DataFrame(raw, columns=["time", "open", "high", "low", "close", "vwap", "volume", "count"])
    df[["close", "volume"]] = df[["close", "volume"]].astype(float)
    return _indicators(df)


def get_price(pair: str) -> float:
    t = api.query_public("Ticker", {"pair": pair})
    tk = list(t["result"].values())[0]
    return (float(tk["b"][0]) + float(tk["a"][0])) / 2


# ── Paper mode ──────────────────────────────────────────────
# Kraken has no paper-trading account, so PAPER=true simulates fills locally:
# real public market data, real signals, real journal — but no orders sent
# and no API keys needed.
PAPER       = os.getenv("CRYPTO_PAPER", os.getenv("PAPER", "true")).lower() == "true"
PAPER_FEE   = FEE                                      # Kraken tier 1 taker unless CRYPTO_FEE_PCT says otherwise
paper_cash  = float(os.getenv("PAPER_START_EQUITY", "10000"))


def cash_balance() -> float:
    """Free cash in the quote currency (EUR or USD)."""
    if PAPER:
        return paper_cash
    result = api.query_private("Balance")
    if result["error"]:
        raise RuntimeError(f"Balance error: {result['error']}")
    balances = result["result"]
    return sum(float(balances.get(code, 0)) for code in QUOTE_CODES[QUOTE])


# ── Orders ──────────────────────────────────────────────────
def place_order(pair: str, side: str, qty: float, price: float) -> tuple[float, float]:
    """Place a limit order. Returns (filled_qty, avg_price).
    Live mode waits up to FILL_WAIT_SEC for the fill, then cancels whatever
    hasn't filled — so the bot never assumes a position it doesn't have."""
    info = PAIR_INFO.get(pair, {"price_dec": 2, "lot_dec": 8, "ordermin": 0})
    qty = rules.round_down(qty, info["lot_dec"])
    price = round(price, info["price_dec"])
    if qty <= 0 or qty < info["ordermin"]:
        log.info(f"{pair}: {qty} is below Kraken's minimum order size — skipped")
        return 0.0, 0.0

    if PAPER:
        global paper_cash
        value = qty * price
        paper_cash += -value * (1 + PAPER_FEE) if side == "buy" else value * (1 - PAPER_FEE)
        log.info(f"[PAPER] {'📈' if side == 'buy' else '📉'} {side.upper()} {pair}: {qty} @ {price} {QUOTE} "
                 f"| simulated cash {paper_cash:,.2f} {QUOTE}")
        return qty, price

    result = api.query_private("AddOrder", {
        "pair": pair, "type": side, "ordertype": "limit",
        "price": str(price), "volume": str(qty),
    })
    if result["error"]:
        raise RuntimeError(f"{side} order failed for {pair}: {result['error']}")
    txid = result["result"]["txid"][0]
    log.info(f"{'📈' if side == 'buy' else '📉'} {side.upper()} {pair}: {qty} @ {price} {QUOTE} | {txid}")

    deadline = time.time() + FILL_WAIT_SEC
    order = {}
    while time.time() < deadline:
        time.sleep(3)
        q = api.query_private("QueryOrders", {"txid": txid})
        order = q.get("result", {}).get(txid, {})
        if order.get("status") == "closed":
            break
    if order.get("status") != "closed":
        api.query_private("CancelOrder", {"txid": txid})
        time.sleep(2)
        q = api.query_private("QueryOrders", {"txid": txid})
        order = q.get("result", {}).get(txid, order)
    filled = float(order.get("vol_exec", 0) or 0)
    avg = float(order.get("price", 0) or 0) or price
    if filled < qty:
        log.warning(f"{pair}: only {filled} of {qty} filled; the rest was cancelled")
    return filled, avg


def market_sell(pair: str, qty: float) -> str | None:
    """Live only: sell at market (used by --kill). Returns Kraken's order id."""
    info = PAIR_INFO.get(pair, {"lot_dec": 8})
    qty = rules.round_down(qty, info["lot_dec"])
    if qty <= 0:
        return None
    result = api.query_private("AddOrder", {"pair": pair, "type": "sell",
                                            "ordertype": "market", "volume": str(qty)})
    if result["error"]:
        raise RuntimeError(f"market sell failed for {pair}: {result['error']}")
    txid = result["result"]["txid"][0]
    log.warning(f"📉 MARKET SELL {pair}: {qty} | {txid}")
    return txid


# ── Main loop ───────────────────────────────────────────────
def run(stopper: ops.Stopper | None = None):
    global paper_cash
    stopper = stopper or ops.Stopper().install()
    ops.start_watchdog(BOT_NAME, ops.watchdog_seconds())
    if PAPER:
        log.info(f"📄 PAPER MODE — simulated fills, start equity {paper_cash:,.0f} {QUOTE}. No orders reach Kraken.")
    else:
        check_kraken_keys()
        log.warning("⚠️  LIVE MODE — real orders will be placed on Kraken.")
    log.info("=" * 62)
    log.info(f"Multi-pair Crypto Bot — {QUOTE} pairs, scanner-driven, same discipline")
    log.info(f"Rules: TP +{TAKE_PROFIT*100:g}% | SL -{STOP_LOSS*100:g}% | 10% pos | "
             f"max {rules.MAX_OPEN_CRYPTO} open | {rules.MAX_TRADES_PER_DAY} trades/day | 5/5 signals ONLY")
    log.info(f"Fees assumed: {FEE*100:.2f}% each way (CRYPTO_FEE_PCT)")
    warning = rules.fee_warning(TAKE_PROFIT, STOP_LOSS, FEE)
    if warning:
        log.warning(f"💸 {warning}")
    log.info("=" * 62)

    state = load_state()
    positions = state["positions"]          # pair -> {"qty", "entry", "base"}
    last_trade = state["last_trade"]        # pair -> ISO time
    if PAPER and state["paper_cash"] is not None:
        paper_cash = float(state["paper_cash"])
    if positions:
        log.info(f"♻️  Restored {len(positions)} open position(s) from {STATE_FILE}: "
                 + ", ".join(f"{p} {v['qty']} @ {v['entry']}" for p, v in positions.items()))
        load_pair_info()                    # rounding rules for selling them
    last_scan = 0.0

    def persist():
        if PAPER:
            state["paper_cash"] = paper_cash
        save_state(state)

    while not stopper.stopping:
        ops.beat(BOT_NAME)
        try:
            # ── Daily reset ─────────────────────────────────
            today = utcnow().date().isoformat()
            if state["day"] != today:
                state["day"] = today
                state["trades_today"] = 0
                state["day_start_equity"] = None
                log.info("🔄 New day: trade counter reset, circuit breaker re-armed.")

            # Mark-to-market equity = cash + open positions
            equity = cash_balance() + sum(p["qty"] * get_price(pair) for pair, p in positions.items())
            if state["day_start_equity"] is None:
                state["day_start_equity"] = equity
                persist()
            day_start_eq = state["day_start_equity"]

            # ── Rule 4: circuit breaker ─────────────────────
            new_entries_allowed = not rules.circuit_breaker_tripped(day_start_eq, equity)
            if not new_entries_allowed:
                log.error("🚨 CIRCUIT BREAKER: -2% daily loss. No new entries until tomorrow.")

            # ── Manage open positions (every cycle) ─────────
            for pair in list(positions):
                pos = positions[pair]
                px  = get_price(pair)
                reason = None
                if rules.should_take_profit(pos["entry"], px, TAKE_PROFIT):
                    reason = f"TP +{TAKE_PROFIT*100:g}%"
                elif rules.should_stop_loss(pos["entry"], px, STOP_LOSS):
                    reason = f"SL -{STOP_LOSS*100:g}%"
                if reason:
                    filled, avg = place_order(pair, "sell", pos["qty"], px)
                    if filled > 0:
                        journal({"time": utcnow().isoformat(timespec="seconds"), "symbol": pair,
                                 "side": "SELL", "qty": filled, "price": avg, "reason": reason})
                        log.info(f"{'✅' if reason.startswith('TP') else '🛑'} {pair} {reason}")
                        pos["qty"] = rules.round_down(pos["qty"] - filled, 8)
                    if pos["qty"] <= 0:
                        del positions[pair]
                    persist()
                time.sleep(KRAKEN_DELAY)

            # ── Scan for entries (every 15 min) ─────────────
            if time.time() - last_scan >= SCAN_EVERY_SEC and new_entries_allowed and not stopper.stopping:
                last_scan = time.time()

                if not rules.crypto_slots_available(len(positions)):
                    log.info(f"⏸  Global cap: {len(positions)}/{rules.MAX_OPEN_CRYPTO} positions open. Not scanning.")
                elif not rules.daily_cap_ok(state["trades_today"]):
                    log.info(f"⏸  Rule 3: {state['trades_today']}/{rules.MAX_TRADES_PER_DAY} trades today. Done for the day.")
                else:
                    found = False
                    for c in top_pairs_with_liquidity():
                        if stopper.stopping:
                            break                # don't start a new entry while shutting down
                        ops.beat(BOT_NAME)
                        pair = c["pair"]
                        if pair in positions:
                            continue
                        lt = parse_time(last_trade.get(pair))
                        if not rules.cooldown_clear(lt, utcnow()):
                            continue

                        df = get_candles(pair)
                        score, ready, cond = score_candidate(df)
                        time.sleep(KRAKEN_DELAY)
                        if not ready:            # 5/5 ONLY. 4/5 = no trade.
                            continue

                        px  = c["ask"]           # realistic: we pay the ask
                        qty = rules.position_size(equity, px)
                        filled, avg = place_order(pair, "buy", qty, px)
                        if filled <= 0:
                            continue

                        found = True
                        positions[pair]  = {"qty": filled, "entry": avg,
                                            "base": PAIR_INFO.get(pair, {}).get("base", "")}
                        last_trade[pair] = utcnow().isoformat()
                        state["trades_today"] += 1
                        persist()        # saved right after the fill, before anything else
                        journal({"time": utcnow().isoformat(timespec="seconds"), "symbol": pair,
                                 "side": "BUY", "qty": filled, "price": avg, "reason": "Scanner 5/5 entry"})
                        log.info(f"📊 {pair}: {filled} @ {avg} | TP {avg*(1+TAKE_PROFIT):.6g} | "
                                 f"SL {avg*(1-STOP_LOSS):.6g} | slots {len(positions)}/{rules.MAX_OPEN_CRYPTO}")

                        if not rules.crypto_slots_available(len(positions)) \
                           or not rules.daily_cap_ok(state["trades_today"]):
                            break
                    if not found and not positions:
                        log.info("⏳ Scan complete — no 5/5 setups. Patience is a position.")

        except Exception as e:
            log.error(f"💥 {e}", exc_info=True)

        persist()
        stopper.wait(MANAGE_EVERY_SEC, beat=lambda: ops.beat(BOT_NAME))

    persist()
    log.info(f"🛑 Stopped safely ({stopper.reason or 'requested'}). State saved to {STATE_FILE}.")
    if positions and not PAPER:
        log.warning(f"While the bot is off, nothing watches the take profit / stop for: {list(positions)}. "
                    "Start it again soon; it will pick these up from the saved state.")


def parse_time(iso: str | None) -> datetime:
    if not iso:
        return datetime(2000, 1, 1, tzinfo=timezone.utc)
    t = datetime.fromisoformat(iso)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def kill_switch():
    """Cancel every open order, then sell the positions the bot saved."""
    if PAPER:
        raise SystemExit("PAPER mode: nothing to kill — no real orders exist.")
    check_kraken_keys()
    log.warning("🔴 KILL SWITCH — cancelling open orders and selling the bot's positions")
    open_orders = api.query_private("OpenOrders")
    for txid in open_orders.get("result", {}).get("open", {}):
        api.query_private("CancelOrder", {"txid": txid})
    state = load_state()
    if state["positions"]:
        load_pair_info()
    for pair, pos in list(state["positions"].items()):
        try:
            if market_sell(pair, pos["qty"]):
                journal({"time": utcnow().isoformat(timespec="seconds"), "symbol": pair,
                         "side": "SELL", "qty": pos["qty"], "price": "", "reason": "Kill switch"})
                del state["positions"][pair]
        except Exception as e:
            log.error(f"{pair}: {e} — sell it on Kraken yourself")
        time.sleep(KRAKEN_DELAY)
    save_state(state)
    log.warning("Done. Check your balances on Kraken.")


if __name__ == "__main__":
    import sys
    if "--kill" in sys.argv:
        kill_switch()
    else:
        run()
