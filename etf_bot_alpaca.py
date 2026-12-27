#!/usr/bin/env python3
"""
etf_bot_alpaca.py — ETF bot for Alpaca (US-listed ETFs, USD), for users OUTSIDE the EU.
────────────────────────────────────────────────────────────────────────────────────────
EU/EEA residents: use etf_bot.py (Interactive Brokers) instead. Alpaca doesn't open
individual accounts in the EU, and EU retail investors can't buy US-listed ETFs.

  Universe: SPY, QQQ, IWM, XLK, XLV, XLE (benchmark: SPY)
  Rule 1: take profit (default +1%, ETF_TAKE_PROFIT_PCT in .env)
  Rule 2: max 10% of the account per position
  Rule 3: max 2 new entries a day, 2-day cooldown per ETF, max 4 open positions
  Rule 4: no new entries after a -2% day
  VIX:    >= 25 no entries · >= 30 halve positions · >= 40 sell everything

Same safety design as the IBKR bot:
  • Entries are day limit orders. As soon as one fills, the bot places a linked
    take profit + stop (OCO, good-till-cancelled) that Alpaca holds for you.
  • State (cooldowns, start equity, the bot's own positions) is saved in
    etf_alpaca_state.json. ETFs you hold yourself are left alone.
  • Prices come from free Yahoo Finance daily bars.

Run:   python3 etf_bot_alpaca.py          Emergency:  python3 etf_bot_alpaca.py --kill
"""
import csv
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
from dotenv import load_dotenv

import etf_logic as L
import ops
import rules

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[RotatingFileHandler("etf_bot_alpaca.log", maxBytes=5_000_000, backupCount=3), logging.StreamHandler()],
)
log = logging.getLogger("etf_bot_alpaca")

# ── Settings (.env) ─────────────────────────────────────────
PAPER         = os.getenv("ETF_PAPER", os.getenv("PAPER", "true")).lower() == "true"
API_KEY       = (os.getenv("ALPACA_API_KEY") or "").strip()
SECRET_KEY    = (os.getenv("ALPACA_SECRET_KEY") or "").strip()
TAKE_PROFIT   = rules.parse_pct(os.getenv("ETF_TAKE_PROFIT_PCT"), rules.TAKE_PROFIT_PCT)
STOP_LOSS     = rules.parse_pct(os.getenv("ETF_STOP_LOSS_PCT"), rules.STOP_LOSS_PCT)
MAX_OPEN      = 4
COOLDOWN_DAYS = 2

UNIVERSE      = ["SPY", "QQQ", "IWM", "XLK", "XLV", "XLE"]
BENCHMARK     = "SPY"
TICK          = 0.01      # US stocks and ETFs above $1 trade in whole cents

JOURNAL       = "trade_journal.csv"
STATE_FILE    = "etf_alpaca_state.json"
BOT_NAME      = "etf_alpaca"
LOOP_SEC      = 60
SCAN_SEC      = 900
VIX_SEC       = 600


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def key_mode_ok(paper: bool, key: str) -> tuple[bool, str]:
    """Alpaca paper keys start with PK, live keys with AK. Refuse a mismatch."""
    if not key:
        return False, "ALPACA_API_KEY is missing from .env"
    k = key.upper()
    if paper and k.startswith("AK"):
        return False, "PAPER=true but ALPACA_API_KEY is a LIVE key (starts with AK). Use your paper key (PK…)."
    if not paper and k.startswith("PK"):
        return False, "PAPER=false but ALPACA_API_KEY is a PAPER key (starts with PK). Use your live key (AK…)."
    return True, "ok"


def enum_str(x) -> str:
    """alpaca-py returns enums (OrderSide.BUY, OrderType.LIMIT); compare by value."""
    return str(getattr(x, "value", x) or "").lower()


def journal(row: dict):
    exists = os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time", "symbol", "side", "qty", "price", "reason"])
        if not exists:
            w.writeheader()
        w.writerow(row)


# ── Market data (free Yahoo daily bars) ─────────────────────
def get_bars(symbol: str) -> pd.DataFrame:
    import yfinance as yf
    hist = yf.Ticker(symbol).history(period="1y", interval="1d", auto_adjust=False)
    if hist is None or hist.empty:
        raise RuntimeError(f"no Yahoo data for {symbol}")
    df = hist.rename(columns=str.lower).reset_index()[["close", "volume"]].astype(float)
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, float("nan")))
    return df


def get_vix(benchmark_closes: list[float]) -> tuple[float, str]:
    try:
        import yfinance as yf
        df = yf.Ticker("^VIX").history(period="5d", interval="1d")
        if df is not None and not df.empty:
            return float(df["Close"].iloc[-1]), "VIX"
    except Exception as e:
        log.warning(f"VIX download failed ({e})")
    proxy = L.realized_vol_proxy(benchmark_closes)
    if proxy is not None:
        return proxy, "volatility estimate from SPY"
    return 26.0, "fail-safe default"


def rel_strength(df: pd.DataFrame, bench: pd.DataFrame, lookback: int = 20) -> float:
    return float(df["close"].iloc[-1] / df["close"].iloc[-lookback]
                 - bench["close"].iloc[-1] / bench["close"].iloc[-lookback])


# ── Alpaca plumbing ─────────────────────────────────────────
def connect():
    ok, msg = key_mode_ok(PAPER, API_KEY)
    if not ok:
        raise SystemExit(f"❌ {msg}")
    from alpaca.trading.client import TradingClient
    client = TradingClient(API_KEY, SECRET_KEY, paper=PAPER)
    acct = client.get_account()
    log.info(f"Connected to Alpaca account {getattr(acct, 'account_number', '')} ({'PAPER' if PAPER else 'LIVE'})")
    return client


def equity_of(client) -> float:
    return float(client.get_account().equity)


def universe_positions(client) -> dict:
    out = {}
    for p in client.get_all_positions():
        qty = float(p.qty)
        if p.symbol in UNIVERSE and qty > 0:
            out[p.symbol] = (qty, float(p.avg_entry_price))
    return out


def open_orders_by_symbol(client) -> dict:
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    out = {}
    for o in client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True)):
        out.setdefault(o.symbol, []).append(o)
    return out


def has_sell(orders: list) -> bool:
    return any(enum_str(o.side) == "sell" for o in orders)


def sell_qty_covered(orders: list) -> float:
    """Shares already covered by open sell orders (an OCO counts once)."""
    return sum(float(o.qty or 0) for o in orders if enum_str(o.side) == "sell")


def has_buy(orders: list) -> bool:
    return any(enum_str(o.side) == "buy" for o in orders)


def place_entry(client, symbol: str, qty: int, price: float, state: dict):
    from alpaca.trading.requests import LimitOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce
    limit = L.round_price(price, TICK, "down")
    if symbol not in state["managed"]:
        state["managed"].append(symbol)
    L.save_state(STATE_FILE, state)
    client.submit_order(LimitOrderRequest(symbol=symbol, qty=qty, side=OrderSide.BUY,
                                          time_in_force=TimeInForce.DAY, limit_price=limit))
    log.info(f"📈 BUY {qty} {symbol} @ ${limit:.2f} (exits are placed as soon as it fills)")


def protect(client, symbol: str, qty: float, entry: float, why: str):
    """Linked take profit + stop (OCO), good-till-cancelled, held at Alpaca."""
    from alpaca.trading.requests import LimitOrderRequest, TakeProfitRequest, StopLossRequest
    from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass
    q = int(qty)
    if q < 1:
        return
    _, tp, sl = L.bracket_prices(entry, TAKE_PROFIT, STOP_LOSS, TICK)
    client.submit_order(LimitOrderRequest(
        symbol=symbol, qty=q, side=OrderSide.SELL, time_in_force=TimeInForce.GTC,
        order_class=OrderClass.OCO, limit_price=tp,
        take_profit=TakeProfitRequest(limit_price=tp), stop_loss=StopLossRequest(stop_price=sl)))
    log.info(f"🛡  {symbol}: TP ${tp:.2f} / SL ${sl:.2f} for {q} shares ({why})")


def market_sell(client, symbol: str, qty: float, why: str):
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce
    q = int(qty)
    if q >= 1:
        client.submit_order(MarketOrderRequest(symbol=symbol, qty=q, side=OrderSide.SELL,
                                               time_in_force=TimeInForce.DAY))
        log.warning(f"📉 SELL {q} {symbol} at market ({why})")


def cancel_all_for(client, orders: list):
    for o in orders:
        client.cancel_order_by_id(o.id)


def sync_fills(client, state: dict):
    """Journal each filled order (and filled OCO leg) in a bot ETF, exactly once."""
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    seen = set(state["journaled_execs"])
    after = now_utc() - timedelta(days=7)
    for o in client.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=after, nested=True)):
        for x in [o] + list(getattr(o, "legs", None) or []):
            filled = float(x.filled_qty or 0)
            if filled <= 0 or str(x.id) in seen or x.symbol not in state["managed"]:
                continue
            side = enum_str(x.side)
            kind = enum_str(x.type)
            reason = "ENTRY" if side == "buy" else {"limit": "TP", "stop": "SL"}.get(kind, "EXIT (manual, VIX rule or kill switch)")
            journal({"time": now_utc().isoformat(timespec="seconds"), "symbol": x.symbol,
                     "side": side.upper(), "qty": filled, "price": float(x.filled_avg_price or 0), "reason": reason})
            log.info(f"🧾 {side.upper()} {filled:g} {x.symbol} @ ${float(x.filled_avg_price or 0):.2f} ({reason})")
            if reason == "ENTRY":
                state["last_trade"][x.symbol] = now_utc().isoformat()
            state["journaled_execs"].append(str(x.id))
            seen.add(str(x.id))


def forget_closed(state: dict, positions: dict, orders: dict):
    for sym in list(state["managed"]):
        if sym not in positions and not has_buy(orders.get(sym, [])):
            state["managed"].remove(sym)


def pdt_blocked(client) -> bool:
    """US Pattern Day Trader limit for accounts under $25,000, while it still applies."""
    acct = client.get_account()
    return float(acct.equity) < 25_000 and int(getattr(acct, "daytrade_count", 0) or 0) >= 3


# ── Kill switch ─────────────────────────────────────────────
def kill_switch():
    client = connect()
    state = L.load_state(STATE_FILE)
    mine, _ = L.split_positions(universe_positions(client), state["managed"])
    orders = open_orders_by_symbol(client)
    log.warning("🔴 KILL SWITCH — cancelling the bot's orders and selling the bot's positions")
    for sym in state["managed"]:
        cancel_all_for(client, orders.get(sym, []))
    time.sleep(3)
    for sym, (qty, _) in mine.items():
        market_sell(client, sym, qty, "kill switch")
    time.sleep(10)
    sync_fills(client, state)
    L.save_state(STATE_FILE, state)
    log.warning("Done. Check your positions on alpaca.markets.")


# ── Main loop ───────────────────────────────────────────────
def run(stopper: ops.Stopper | None = None):
    stopper = stopper or ops.Stopper().install()
    ops.start_watchdog(BOT_NAME, ops.watchdog_seconds())
    beat = lambda: ops.beat(BOT_NAME)   # noqa: E731
    log.info("=" * 64)
    log.info(f"ETF Bot (Alpaca, US ETFs) | {'📄 PAPER' if PAPER else '⚠️  LIVE'}")
    log.info(f"Rules: TP +{TAKE_PROFIT*100:g}% | SL -{STOP_LOSS*100:g}% | 10% per position | "
             f"max {MAX_OPEN} open | {rules.MAX_TRADES_PER_DAY} entries/day | {COOLDOWN_DAYS}-day cooldown")
    log.info("=" * 64)

    state = L.load_state(STATE_FILE)
    client = None
    last_scan = last_vix_check = 0.0
    vix, bench_closes = 26.0, []
    warned_foreign = set()

    try:
        while not stopper.stopping:
            beat()
            try:
                if client is None:
                    client = connect()

                sync_fills(client, state)
                equity = equity_of(client)
                today = now_utc().date().isoformat()
                if state["entries_day"] != today:
                    state["entries_day"], state["entries_today"] = today, 0
                if state["day"] != today or not state["day_start_equity"]:
                    state["day"], state["day_start_equity"] = today, equity
                    log.info(f"🔄 New day. Start equity ${equity:,.2f}")
                breaker = rules.circuit_breaker_tripped(state["day_start_equity"], equity)
                if breaker:
                    log.error("🚨 CIRCUIT BREAKER: -2% today. No new entries until tomorrow.")

                positions_all = universe_positions(client)
                orders = open_orders_by_symbol(client)
                forget_closed(state, positions_all, orders)
                positions, foreign = L.split_positions(positions_all, state["managed"])
                for sym in set(foreign) - warned_foreign:
                    log.info(f"{sym}: you hold this yourself — the bot will leave it alone")
                    warned_foreign.add(sym)
                L.save_state(STATE_FILE, state)

                if not client.get_clock().is_open:
                    stopper.wait(300, beat=beat)
                    continue

                # Safety net: every bot position gets a take profit + stop at Alpaca
                protected_now = False
                for sym, (qty, avg) in positions.items():
                    uncovered = qty - sell_qty_covered(orders.get(sym, []))
                    if uncovered >= 1:   # new fill, partial fill, or exits cancelled by hand
                        protect(client, sym, uncovered, avg, "shares without exits")
                        protected_now = True
                if protected_now:
                    time.sleep(1)
                    orders = open_orders_by_symbol(client)

                if time.time() - last_vix_check >= VIX_SEC:
                    last_vix_check = time.time()
                    try:
                        bench_closes = get_bars(BENCHMARK)["close"].tolist()
                    except Exception as e:
                        log.warning(f"Benchmark data failed ({e})")
                    vix, src = get_vix(bench_closes)
                    log.info(f"Fear gauge: {vix:.1f} ({src}) → {rules.vix_action(vix)}")
                action = rules.vix_action(vix)

                if action == "EXIT_ALL" and state["exit_all_on"] != today:
                    log.error(f"🚨 Fear gauge {vix:.1f}: selling all bot positions")
                    for sym in positions:
                        cancel_all_for(client, orders.get(sym, []))
                    time.sleep(3)
                    for sym, (qty, _) in positions.items():
                        market_sell(client, sym, qty, f"fear gauge {vix:.1f}")
                    state["exit_all_on"] = today
                    L.save_state(STATE_FILE, state)

                elif action == "REDUCE":
                    for sym, (qty, avg) in positions.items():
                        if state["reduced_on"].get(sym) == today or qty < 2:
                            continue
                        cancel_all_for(client, orders.get(sym, []))
                        time.sleep(2)
                        half = int(qty // 2)
                        market_sell(client, sym, half, f"fear gauge {vix:.1f}")
                        protect(client, sym, qty - half, avg, "after halving")
                        state["reduced_on"][sym] = today
                    L.save_state(STATE_FILE, state)

                elif action == "OK" and not breaker and time.time() - last_scan >= SCAN_SEC:
                    last_scan = time.time()
                    if pdt_blocked(client):
                        log.warning("Pattern Day Trader limit reached — no new entries today")
                    else:
                        bench = get_bars(BENCHMARK)
                        pending = {s for s, os_ in orders.items() if has_buy(os_)}
                        n_open = len(set(positions) | (pending & set(UNIVERSE)))
                        for sym in UNIVERSE:
                            if stopper.stopping:
                                break    # no new entries while shutting down
                            if sym in positions or sym in pending or sym in foreign:
                                continue
                            if n_open >= MAX_OPEN or not rules.daily_cap_ok(state["entries_today"]):
                                break
                            try:
                                df = get_bars(sym)
                            except Exception as e:
                                log.warning(f"{sym}: data failed ({e})")
                                continue
                            r = df.iloc[-1]
                            if not rules.etf_entry_ok(
                                    r["ema21"], r["ema50"], r["rsi"], vix, rel_strength(df, bench),
                                    L.days_since(state["last_trade"].get(sym), now_utc()), n_open,
                                    max_open=MAX_OPEN, cooldown_days=COOLDOWN_DAYS):
                                continue
                            px = float(r["close"])
                            qty = int(rules.position_size(equity, px))
                            if qty < 1:
                                log.info(f"{sym}: one share (${px:,.2f}) is more than 10% of the account — skipped")
                                continue
                            place_entry(client, sym, qty, px, state)
                            n_open += 1
                            state["entries_today"] += 1
                            L.save_state(STATE_FILE, state)

                stopper.wait(LOOP_SEC, beat=beat)

            except (SystemExit, KeyboardInterrupt):
                raise
            except Exception as e:
                log.error(f"💥 {e}", exc_info=True)
                client = None      # reconnect on the next pass
                stopper.wait(60, beat=beat)
        log.info(f"🛑 Stopped safely ({stopper.reason or 'requested'}). "
                 "Take profits and stops already at Alpaca stay active.")
    except KeyboardInterrupt:
        log.info("Stopped by you (Ctrl+C). Take profits and stops already at Alpaca stay active.")
    finally:
        L.save_state(STATE_FILE, state)


if __name__ == "__main__":
    if "--kill" in sys.argv:
        kill_switch()
    else:
        run()
