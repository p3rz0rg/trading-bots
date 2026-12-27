#!/usr/bin/env python3
"""
crypto_bot.py — Multi-pair crypto bot for Kraken or Bitvavo
────────────────────────────────────────────────────────────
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
  • Exchange: Kraken (default) or Bitvavo, whose lower fees suit small accounts
    (CRYPTO_EXCHANGE in .env; see exchanges.py)
"""
import csv
import logging
from logging.handlers import RotatingFileHandler
import os
import time
from datetime import datetime, timezone

import pandas as pd
from dotenv import load_dotenv

import exchanges
import ops
import rules
from scanner import _indicators, score_candidate, quote_currency

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[RotatingFileHandler("crypto_bot.log", maxBytes=5_000_000, backupCount=3), logging.StreamHandler()],
)
log = logging.getLogger(__name__)

# The exchange: Kraken (default) or Bitvavo, set by CRYPTO_EXCHANGE in .env
EX           = exchanges.get()
EXCHANGE     = EX.name
QUOTE        = quote_currency()
TAKE_PROFIT  = rules.parse_pct(os.getenv("CRYPTO_TAKE_PROFIT_PCT"), rules.TAKE_PROFIT_PCT)
STOP_LOSS    = rules.parse_pct(os.getenv("CRYPTO_STOP_LOSS_PCT"), rules.STOP_LOSS_PCT)
# The exchange's fee per side, in percent. Defaults: Kraken 0.80 (tier 1 taker since
# 9 July 2026), Bitvavo 0.25 (entry-tier taker). Used for paper fills and the fee
# warning; the exchange charges what it charges either way.
FEE          = rules.parse_pct(os.getenv("CRYPTO_FEE_PCT"), EX.default_fee, low=0.0, high=2.0)

JOURNAL          = "trade_journal.csv"
STATE_FILE       = "crypto_state.json"
BOT_NAME         = "crypto"
SCAN_TOP_N       = 30      # pairs to scan, ranked by 24h volume
CANDLE_INTERVAL  = 240     # 4h candles
SCAN_EVERY_SEC   = 900     # full market rescan every 15 min
MANAGE_EVERY_SEC = 60      # open positions checked every minute
FILL_WAIT_SEC    = 30      # live mode: how long to wait for a limit order to fill

PAIR_INFO: dict = EX.info  # pair -> rounding rules and base asset, loaded from the exchange

DEFAULT_STATE = {
    "exchange": None,         # which exchange the positions are on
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


def exchange_mismatch(state: dict) -> str | None:
    """Open positions saved on one exchange can't be managed on another."""
    saved = state.get("exchange")
    if state.get("positions") and saved and saved != EXCHANGE:
        return (f"{STATE_FILE} holds open positions on {saved}, but CRYPTO_EXCHANGE is {EXCHANGE}. "
                f"Switch back to {saved} until they're closed (or sell them there), then change exchange.")
    return None


# ── Market data ─────────────────────────────────────────────
def load_pair_info() -> list[str]:
    """Rounding rules and base asset for every tradeable pair in QUOTE."""
    return EX.markets(QUOTE)


def top_pairs_with_liquidity() -> list[dict]:
    """Top pairs by 24h volume (in QUOTE) that ALSO pass the liquidity filter."""
    pairs = load_pair_info()
    rows = [r for r in EX.tickers(pairs) if rules.liquidity_ok(r["vol"], r["bid"], r["ask"])]
    rows.sort(key=lambda r: r["vol"], reverse=True)
    kept = rows[:SCAN_TOP_N]
    log.info(f"Liquidity filter: {len(kept)} tradeable {QUOTE} pairs on {EXCHANGE} "
             f"(min {rules.MIN_24H_VOLUME_USD/1e6:.0f}M {QUOTE} volume, max {rules.MAX_SPREAD_PCT*100:.1f}% spread)")
    return kept


def get_candles(pair: str) -> pd.DataFrame:
    return _indicators(EX.candles(pair, CANDLE_INTERVAL))


def get_price(pair: str) -> float:
    bid, ask = EX.book(pair)
    return (bid + ask) / 2


# ── Paper mode ──────────────────────────────────────────────
# Neither exchange has a paper-trading account, so PAPER=true simulates fills
# locally: real public market data, real signals, real journal — but no orders
# sent and no API keys needed.
PAPER       = os.getenv("CRYPTO_PAPER", os.getenv("PAPER", "true")).lower() == "true"
PAPER_FEE   = FEE
paper_cash  = float(os.getenv("PAPER_START_EQUITY", "10000"))


def cash_balance() -> float:
    """Cash in the quote currency (EUR or USD)."""
    if PAPER:
        return paper_cash
    return EX.quote_balance(QUOTE)


# ── Orders ──────────────────────────────────────────────────
def place_order(pair: str, side: str, qty: float, price: float) -> tuple[float, float]:
    """Place a limit order. Returns (filled_qty, avg_price).
    Live mode waits up to FILL_WAIT_SEC for the fill, then cancels whatever
    hasn't filled — so the bot never assumes a position it doesn't have."""
    qty = EX.round_qty(pair, qty)
    price = EX.round_price(pair, price)
    if EX.too_small(pair, qty, price):
        log.info(f"{pair}: {qty} (≈{qty * price:,.2f} {QUOTE}) is below {EXCHANGE}'s minimum order — skipped")
        return 0.0, 0.0

    if PAPER:
        global paper_cash
        value = qty * price
        paper_cash += -value * (1 + PAPER_FEE) if side == "buy" else value * (1 - PAPER_FEE)
        log.info(f"[PAPER] {'📈' if side == 'buy' else '📉'} {side.upper()} {pair}: {qty} @ {price} {QUOTE} "
                 f"| simulated cash {paper_cash:,.2f} {QUOTE}")
        return qty, price

    order_id = EX.limit_order(pair, side, qty, price)
    log.info(f"{'📈' if side == 'buy' else '📉'} {side.upper()} {pair}: {qty} @ {price} {QUOTE} | {order_id}")

    deadline = time.time() + FILL_WAIT_SEC
    order = {"done": False, "filled": 0.0, "avg": 0.0}
    while time.time() < deadline:
        time.sleep(3)
        order = EX.get_order(pair, order_id)
        if order["done"]:
            break
    if not order["done"]:
        EX.cancel(pair, order_id)
        time.sleep(2)
        order = EX.get_order(pair, order_id)
    filled, avg = order["filled"], order["avg"] or price
    if filled < qty:
        log.warning(f"{pair}: only {filled} of {qty} filled; the rest was cancelled")
    return filled, avg


def market_sell(pair: str, qty: float) -> str | None:
    """Live only: sell at market (used by --kill). Returns the exchange's order id."""
    qty = EX.round_qty(pair, qty)
    if qty <= 0:
        return None
    order_id = EX.market_sell(pair, qty)
    log.warning(f"📉 MARKET SELL {pair}: {qty} | {order_id}")
    return order_id


# ── Main loop ───────────────────────────────────────────────
def run(stopper: ops.Stopper | None = None):
    global paper_cash
    stopper = stopper or ops.Stopper().install()
    ops.start_watchdog(BOT_NAME, ops.watchdog_seconds())
    if PAPER:
        log.info(f"📄 PAPER MODE — simulated fills, start equity {paper_cash:,.0f} {QUOTE}. "
                 f"No orders reach {EXCHANGE}.")
    else:
        EX.check_keys()
        log.warning(f"⚠️  LIVE MODE — real orders will be placed on {EXCHANGE}.")
    log.info("=" * 62)
    log.info(f"Multi-pair Crypto Bot — {EXCHANGE}, {QUOTE} pairs, scanner-driven, same discipline")
    log.info(f"Rules: TP +{TAKE_PROFIT*100:g}% | SL -{STOP_LOSS*100:g}% | 10% pos | "
             f"max {rules.MAX_OPEN_CRYPTO} open | {rules.MAX_TRADES_PER_DAY} trades/day | 5/5 signals ONLY")
    log.info(f"Fees assumed: {FEE*100:.2f}% each way (CRYPTO_FEE_PCT)")
    warning = rules.fee_warning(TAKE_PROFIT, STOP_LOSS, FEE)
    if warning:
        log.warning(f"💸 {warning}")
    log.info("=" * 62)

    state = load_state()
    mismatch = exchange_mismatch(state)
    if mismatch:
        raise SystemExit(f"❌ {mismatch}")
    state["exchange"] = EXCHANGE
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
                time.sleep(EX.call_delay)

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
                        time.sleep(EX.call_delay)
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
    EX.check_keys()
    state = load_state()
    mismatch = exchange_mismatch(state)
    if mismatch:
        raise SystemExit(f"❌ {mismatch}")
    log.warning(f"🔴 KILL SWITCH — cancelling open orders on {EXCHANGE} and selling the bot's positions")
    EX.cancel_all()
    if state["positions"]:
        load_pair_info()
    for pair, pos in list(state["positions"].items()):
        try:
            if market_sell(pair, pos["qty"]):
                journal({"time": utcnow().isoformat(timespec="seconds"), "symbol": pair,
                         "side": "SELL", "qty": pos["qty"], "price": "", "reason": "Kill switch"})
                del state["positions"][pair]
        except Exception as e:
            log.error(f"{pair}: {e} — sell it on {EXCHANGE} yourself")
        time.sleep(EX.call_delay)
    save_state(state)
    log.warning(f"Done. Check your balances on {EXCHANGE}.")


if __name__ == "__main__":
    import sys
    if "--kill" in sys.argv:
        kill_switch()
    else:
        run()
