#!/usr/bin/env python3
"""
etf_bot.py — ETF bot for Interactive Brokers (IBKR), trading UCITS ETFs on Xetra in EUR.
──────────────────────────────────────────────────────────────────────────────────────
Replaces the Alpaca version, which isn't available to retail traders in Slovakia.

  Universe: SXR8 (S&P 500), SXRV (Nasdaq 100), ZPRR (Russell 2000),
            QDVE (Tech), QDVG (Health Care), QDVF (Energy) — the EU versions of
            SPY, QQQ, IWM, XLK, XLV, XLE.
  Rule 1: take profit (default +1%, ETF_TAKE_PROFIT_PCT in .env)
  Rule 2: max 10% of the account per position
  Rule 3: max 2 new entries a day, 2-day cooldown per ETF, max 4 open positions
  Rule 4: no new entries after a -2% day
  VIX:    >= 25 no entries · >= 30 halve positions · >= 40 sell everything

What's different from the Alpaca version:
  • Every entry is a BRACKET order: the take profit and stop loss are sent to
    IBKR together with the entry and stay at the broker (good-till-cancelled).
    Exits keep working even if this bot, IB Gateway or your computer stops.
  • Cooldowns, the day's start equity and the bot's own positions are saved in
    etf_state.json, so a restart doesn't forget them.
  • The bot only manages positions it opened itself. ETFs you hold yourself in
    the same account are left alone, and the bot won't trade those tickers.
  • Pattern Day Trader guard removed: IBKR Ireland (EU) accounts aren't subject to it.
  • Safe shutdown: a stop signal (docker stop, Ctrl+C) lets the current step finish,
    then saves the state and disconnects. Exits already at IBKR keep working.

Needs IB Gateway (or TWS) running and logged in. See README → "ETF bot: Interactive Brokers".
Run:   python3 etf_bot.py          Emergency:  python3 etf_bot.py --kill
"""
import csv
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd
from dotenv import load_dotenv

import etf_logic as L
import ops
import rules

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[RotatingFileHandler("etf_bot.log", maxBytes=5_000_000, backupCount=3), logging.StreamHandler()],
)
log = logging.getLogger("etf_bot")

# ── Settings (.env) ─────────────────────────────────────────
PAPER         = os.getenv("ETF_PAPER", os.getenv("PAPER", "true")).lower() == "true"
IB_HOST       = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT       = int(os.getenv("IB_PORT", "4002"))          # IB Gateway: 4002 paper, 4001 live
IB_CLIENT_ID  = int(os.getenv("IB_CLIENT_ID", "11"))
DATA_SOURCE   = os.getenv("ETF_DATA_SOURCE", "yahoo").lower()   # yahoo (free) or ibkr (needs subscription)
TAKE_PROFIT   = rules.parse_pct(os.getenv("ETF_TAKE_PROFIT_PCT"), rules.TAKE_PROFIT_PCT)
STOP_LOSS     = rules.parse_pct(os.getenv("ETF_STOP_LOSS_PCT"), rules.STOP_LOSS_PCT)
MAX_OPEN      = 4
COOLDOWN_DAYS = 2

JOURNAL       = "trade_journal.csv"
STATE_FILE    = "etf_state.json"
BOT_NAME      = "etf"
LOOP_SEC      = 60        # how often fills and positions are checked
SCAN_SEC      = 900       # how often entries are looked for (daily bars, no need to rush)
VIX_SEC       = 600       # how often the fear gauge is refreshed


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def journal(row: dict):
    exists = os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time", "symbol", "side", "qty", "price", "reason"])
        if not exists:
            w.writeheader()
        w.writerow(row)


def num(x) -> float:
    """ib_async 3.x returns prices and sizes as Decimal (or None)."""
    return float(x) if x is not None else 0.0


# ── Market data ─────────────────────────────────────────────
def bars_yahoo(symbol: str) -> pd.DataFrame:
    import yfinance as yf
    df = yf.Ticker(L.yahoo_ticker(symbol)).history(period="1y", interval="1d", auto_adjust=False)
    if df is None or df.empty:
        raise RuntimeError(f"no Yahoo data for {L.yahoo_ticker(symbol)}")
    df = df.rename(columns=str.lower).reset_index()
    return df[["close", "volume"]].astype(float)


def bars_ibkr(ib, contract) -> pd.DataFrame:
    bars = ib.reqHistoricalData(contract, endDateTime="", durationStr="1 Y",
                                barSizeSetting="1 day", whatToShow="TRADES", useRTH=True)
    if not bars:
        raise RuntimeError(f"no IBKR data for {contract.symbol} "
                           "(market data subscription missing? set ETF_DATA_SOURCE=yahoo)")
    return pd.DataFrame({"close": [num(b.close) for b in bars],
                         "volume": [num(b.volume) for b in bars]})


def get_bars(ib, symbol: str, contract) -> pd.DataFrame:
    df = bars_ibkr(ib, contract) if DATA_SOURCE == "ibkr" else bars_yahoo(symbol)
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, float("nan")))
    return df


def get_vix(benchmark_closes: list[float]) -> tuple[float, str]:
    """Real VIX from Yahoo; otherwise a volatility estimate from SXR8;
    otherwise assume danger (26 → no new entries). Fail-safe, never fail-open."""
    try:
        import yfinance as yf
        df = yf.Ticker("^VIX").history(period="5d", interval="1d")
        if df is not None and not df.empty:
            return float(df["Close"].iloc[-1]), "VIX"
    except Exception as e:
        log.warning(f"VIX download failed ({e})")
    proxy = L.realized_vol_proxy(benchmark_closes)
    if proxy is not None:
        return proxy, "volatility estimate from SXR8"
    return 26.0, "fail-safe default"


def rel_strength(df: pd.DataFrame, bench: pd.DataFrame, lookback: int = 20) -> float:
    r_sym = df["close"].iloc[-1] / df["close"].iloc[-lookback] - 1
    r_bench = bench["close"].iloc[-1] / bench["close"].iloc[-lookback] - 1
    return float(r_sym - r_bench)


# ── IBKR plumbing ───────────────────────────────────────────
def connect():
    from ib_async import IB
    ib = IB()
    try:
        ib.connect(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=20)
    except (ConnectionRefusedError, OSError, TimeoutError) as e:
        raise ConnectionError(
            f"Can't reach IB Gateway at {IB_HOST}:{IB_PORT} ({e}). Is IB Gateway running and "
            "logged in, is the API enabled, and does the port match IB_PORT in .env?") from None
    accounts = ib.managedAccounts()
    if not accounts:
        ib.disconnect()
        raise SystemExit("❌ Connected to IB Gateway, but no account was reported.")
    ok, msg = L.account_mode_ok(PAPER, accounts[0])
    if not ok:
        ib.disconnect()
        raise SystemExit(f"❌ {msg}")
    log.info(f"Connected to IBKR account {accounts[0]} ({'PAPER' if PAPER else 'LIVE'}) "
             f"via {IB_HOST}:{IB_PORT}")
    return ib


def make_contracts(ib) -> dict:
    """Look up each ETF at IBKR. Anything IBKR can't find is skipped, not fatal."""
    from ib_async import Stock
    out = {}
    for sym in L.UNIVERSE:
        c = Stock(sym, "SMART", L.IB_CURRENCY, primaryExchange=L.IB_PRIMARY_EXCH)
        try:
            q = ib.qualifyContracts(c)
            if q and q[0] is not None and getattr(q[0], "conId", 0):
                out[sym] = q[0]
            else:
                log.warning(f"{sym}: not found at IBKR — skipped. Check the ticker and ISIN.")
        except Exception as e:
            log.warning(f"{sym}: lookup failed ({e}) — skipped")
    return out


def get_tick(ib, contract, price: float) -> float:
    """The valid price step for this ETF at this price on Xetra (IBKR market rules)."""
    try:
        details = ib.reqContractDetails(contract)
        if details:
            d = details[0]
            exchanges = str(getattr(d, "validExchanges", "") or "").split(",")
            rule_ids = str(getattr(d, "marketRuleIds", "") or "").split(",")
            rule_id = None
            if L.IB_PRIMARY_EXCH in exchanges and len(rule_ids) == len(exchanges):
                rule_id = rule_ids[exchanges.index(L.IB_PRIMARY_EXCH)]
            elif rule_ids and rule_ids[0]:
                rule_id = rule_ids[0]
            if rule_id:
                incs = ib.reqMarketRule(int(rule_id)) or []
                pairs = [(num(i.lowEdge), num(i.increment)) for i in incs]
                if pairs:
                    return L.tick_for_price(price, pairs)
            if num(getattr(d, "minTick", 0)) > 0:
                return num(d.minTick)
    except Exception as e:
        log.warning(f"{contract.symbol}: tick lookup failed ({e}), using 0.01")
    return 0.01


def net_liquidation(ib) -> float:
    for v in ib.accountSummary():
        if v.tag == "NetLiquidation":
            if v.currency and v.currency != L.IB_CURRENCY:
                log.warning(f"Account base currency is {v.currency}, but the ETFs trade in EUR. "
                            "Position sizes will be approximate — set the base currency to EUR.")
            return float(str(v.value))
    raise RuntimeError("NetLiquidation not reported by IBKR")


def universe_positions(ib) -> dict:
    """symbol -> (qty, avg_cost) for long positions in our universe."""
    out = {}
    for p in ib.positions():
        sym = p.contract.symbol
        qty = num(p.position)
        if sym in L.UNIVERSE and qty > 0:
            out[sym] = (qty, num(p.avgCost))
    return out


def open_orders_by_symbol(ib) -> dict:
    """symbol -> list of open Trade objects."""
    out = {}
    for t in ib.openTrades():
        out.setdefault(t.contract.symbol, []).append(t)
    return out


def place_bracket(ib, contract, qty: int, entry: float, tick: float, state: dict):
    e, tp, sl = L.bracket_prices(entry, TAKE_PROFIT, STOP_LOSS, tick)
    bracket = ib.bracketOrder("BUY", qty, e, tp, sl)
    bracket.parent.tif = "DAY"            # an unfilled entry expires at the close
    bracket.takeProfit.tif = "GTC"        # exits stay at IBKR until they fill
    bracket.stopLoss.tif = "GTC"
    if contract.symbol not in state["managed"]:
        state["managed"].append(contract.symbol)   # from now on this ETF is the bot's
    L.save_state(STATE_FILE, state)
    for o in bracket:
        ib.placeOrder(contract, o)
    log.info(f"📈 BRACKET {contract.symbol}: buy {qty} @ €{e:.3f} | TP €{tp:.3f} | SL €{sl:.3f}")


def protect(ib, contract, qty: float, entry: float, tick: float, why: str):
    """Place a linked take profit + stop (one cancels the other) for an
    existing position, e.g. after the VIX rule halved it."""
    from ib_async import LimitOrder, StopOrder
    q = int(qty)
    if q < 1:
        return
    _, tp, sl = L.bracket_prices(entry, TAKE_PROFIT, STOP_LOSS, tick)
    orders = [LimitOrder("SELL", q, tp), StopOrder("SELL", q, sl)]
    for o in orders:
        o.tif = "GTC"
    ib.oneCancelsAll(orders, f"protect-{contract.symbol}-{int(time.time())}", 1)
    for o in orders:
        ib.placeOrder(contract, o)
    log.warning(f"🛡  {contract.symbol}: placed TP €{tp:.3f} / SL €{sl:.3f} for {q} shares ({why})")


def market_sell(ib, contract, qty: float, why: str):
    from ib_async import MarketOrder
    q = int(qty)
    if q >= 1:
        ib.placeOrder(contract, MarketOrder("SELL", q))
        log.warning(f"📉 SELL {q} {contract.symbol} at market ({why})")


# ── Journal from real fills ─────────────────────────────────
def sync_fills(ib, state: dict):
    """Write every new fill in an ETF the bot manages to the journal, exactly once.
    An entry fill starts that ETF's cooldown."""
    order_types = {t.order.orderId: t.order.orderType for t in ib.trades()}
    seen = set(state["journaled_execs"])
    for f in ib.fills():
        ex = f.execution
        sym = f.contract.symbol
        if ex.execId in seen or sym not in state["managed"]:
            continue
        reason = L.fill_reason(ex.side, order_types.get(ex.orderId))
        side = "BUY" if reason == "ENTRY" else "SELL"
        journal({"time": now_utc().isoformat(timespec="seconds"), "symbol": sym,
                 "side": side, "qty": num(ex.shares), "price": num(ex.price), "reason": reason})
        log.info(f"🧾 {side} {num(ex.shares):g} {sym} @ €{num(ex.price):.3f} ({reason})")
        if reason == "ENTRY":
            state["last_trade"][sym] = now_utc().isoformat()
        state["journaled_execs"].append(ex.execId)
        seen.add(ex.execId)


def forget_closed(state: dict, positions: dict, orders: dict):
    """Once a managed position is fully sold and no entry is pending, it's no longer the bot's."""
    for sym in list(state["managed"]):
        pending_buy = any(t.order.action == "BUY" for t in orders.get(sym, []))
        if sym not in positions and not pending_buy:
            state["managed"].remove(sym)


# ── Kill switch ─────────────────────────────────────────────
def kill_switch():
    ib = connect()
    contracts = make_contracts(ib)
    state = L.load_state(STATE_FILE)
    mine, _ = L.split_positions(universe_positions(ib), state["managed"])
    log.warning("🔴 KILL SWITCH — cancelling the bot's orders and selling the bot's positions")
    orders = open_orders_by_symbol(ib)
    for sym in L.UNIVERSE:
        if sym in state["managed"]:
            for t in orders.get(sym, []):
                ib.cancelOrder(t.order)
    ib.sleep(3)
    for sym, (qty, _) in mine.items():
        if sym in contracts:
            market_sell(ib, contracts[sym], qty, "kill switch")
    ib.sleep(10)
    sync_fills(ib, state)
    L.save_state(STATE_FILE, state)
    log.warning("Done. Check the positions in IB Gateway or Client Portal.")
    ib.disconnect()


# ── Main loop ───────────────────────────────────────────────
def run(stopper: ops.Stopper | None = None):
    stopper = stopper or ops.Stopper().install()
    ops.start_watchdog(BOT_NAME, ops.watchdog_seconds())
    beat = lambda: ops.beat(BOT_NAME)   # noqa: E731
    log.info("=" * 64)
    log.info(f"ETF Bot (IBKR) | {'📄 PAPER' if PAPER else '⚠️  LIVE'} | data: {DATA_SOURCE}")
    log.info(f"Rules: TP +{TAKE_PROFIT*100:g}% | SL -{STOP_LOSS*100:g}% | 10% per position | "
             f"max {MAX_OPEN} open | {rules.MAX_TRADES_PER_DAY} entries/day | {COOLDOWN_DAYS}-day cooldown | "
             "-2% day halts entries")
    log.info("=" * 64)

    state = L.load_state(STATE_FILE)
    ib, contracts = None, {}
    last_scan = last_vix_check = 0.0
    vix, vix_src = 26.0, "not checked yet"
    bench_closes: list[float] = []
    warned_foreign = set()

    try:
        while not stopper.stopping:
            beat()
            try:
                # ── Connection (reconnects after a Gateway restart) ──
                if ib is None or not ib.isConnected():
                    ib = connect()
                    contracts = make_contracts(ib)
                    if L.BENCHMARK not in contracts:
                        log.warning(f"Benchmark {L.BENCHMARK} unavailable — no entries until it is")

                sync_fills(ib, state)

                # ── Day start equity + Rule 4 ──
                equity = net_liquidation(ib)
                today = now_utc().date().isoformat()
                if state["entries_day"] != today:
                    state["entries_day"], state["entries_today"] = today, 0
                if state["day"] != today or not state["day_start_equity"]:
                    state["day"], state["day_start_equity"] = today, equity
                    log.info(f"🔄 New day. Start equity €{equity:,.2f}")
                breaker = rules.circuit_breaker_tripped(state["day_start_equity"], equity)
                if breaker:
                    log.error("🚨 CIRCUIT BREAKER: -2% today. No new entries until tomorrow "
                              "(take profits and stops already at IBKR stay active).")

                positions_all = universe_positions(ib)
                orders = open_orders_by_symbol(ib)
                forget_closed(state, positions_all, orders)
                positions, foreign = L.split_positions(positions_all, state["managed"])
                for sym in set(foreign) - warned_foreign:
                    log.info(f"{sym}: you hold this yourself — the bot will leave it alone")
                    warned_foreign.add(sym)
                L.save_state(STATE_FILE, state)

                if not L.is_xetra_open(now_utc()):
                    stopper.wait(300, sleeper=ib.sleep, beat=beat)
                    continue

                # ── Safety net: each bot position must have a resting sell order ──
                protected_now = False
                for sym, (qty, avg) in positions.items():
                    has_sell = any(t.order.action == "SELL" for t in orders.get(sym, []))
                    if not has_sell and sym in contracts:
                        protect(ib, contracts[sym], qty, avg, get_tick(ib, contracts[sym], avg),
                                "position had no take profit / stop")
                        protected_now = True
                if protected_now:
                    ib.sleep(1)
                    orders = open_orders_by_symbol(ib)   # so the VIX rules below see the new orders

                # ── Fear gauge ──
                if time.time() - last_vix_check >= VIX_SEC:
                    last_vix_check = time.time()
                    if L.BENCHMARK in contracts:
                        try:
                            bench_closes = get_bars(ib, L.BENCHMARK, contracts[L.BENCHMARK])["close"].tolist()
                        except Exception as e:
                            log.warning(f"Benchmark data failed ({e})")
                    vix, vix_src = get_vix(bench_closes)
                    log.info(f"Fear gauge: {vix:.1f} ({vix_src}) → {rules.vix_action(vix)}")
                action = rules.vix_action(vix)

                if action == "EXIT_ALL" and state["exit_all_on"] != today:
                    log.error(f"🚨 Fear gauge {vix:.1f} ≥ {rules.VIX_EXIT_ALL}: selling all bot positions")
                    for sym in positions:
                        for t in orders.get(sym, []):
                            ib.cancelOrder(t.order)
                    ib.sleep(3)
                    for sym, (qty, _) in positions.items():
                        if sym in contracts:
                            market_sell(ib, contracts[sym], qty, f"fear gauge {vix:.1f}")
                    state["exit_all_on"] = today
                    L.save_state(STATE_FILE, state)

                elif action == "REDUCE":
                    for sym, (qty, avg) in positions.items():
                        if state["reduced_on"].get(sym) == today or sym not in contracts or qty < 2:
                            continue
                        log.warning(f"Fear gauge {vix:.1f} ≥ {rules.VIX_REDUCE}: halving {sym}")
                        for t in orders.get(sym, []):
                            ib.cancelOrder(t.order)
                        ib.sleep(2)
                        half = int(qty // 2)
                        market_sell(ib, contracts[sym], half, f"fear gauge {vix:.1f}")
                        protect(ib, contracts[sym], qty - half, avg,
                                get_tick(ib, contracts[sym], avg), "after halving")
                        state["reduced_on"][sym] = today
                    L.save_state(STATE_FILE, state)

                # ── Entries ──
                elif (action == "OK" and not breaker and L.BENCHMARK in contracts
                      and time.time() - last_scan >= SCAN_SEC):
                    last_scan = time.time()
                    bench = get_bars(ib, L.BENCHMARK, contracts[L.BENCHMARK])
                    pending = {s for s, ts in orders.items() if any(t.order.action == "BUY" for t in ts)}
                    n_open = len(set(positions) | (pending & set(L.UNIVERSE)))
                    for sym, contract in contracts.items():
                        if stopper.stopping:
                            break        # no new entries while shutting down
                        if sym in positions or sym in pending or sym in foreign:
                            continue
                        if n_open >= MAX_OPEN:
                            log.info(f"⏸  {n_open}/{MAX_OPEN} positions open — no new entries")
                            break
                        if not rules.daily_cap_ok(state["entries_today"]):
                            log.info(f"⏸  Rule 3: {state['entries_today']} entries today — done for the day")
                            break
                        try:
                            df = get_bars(ib, sym, contract)
                        except Exception as e:
                            log.warning(f"{sym}: data failed ({e})")
                            continue
                        r = df.iloc[-1]
                        ok = rules.etf_entry_ok(
                            r["ema21"], r["ema50"], r["rsi"], vix, rel_strength(df, bench),
                            L.days_since(state["last_trade"].get(sym), now_utc()), n_open,
                            max_open=MAX_OPEN, cooldown_days=COOLDOWN_DAYS)
                        if not ok:
                            continue
                        px = float(r["close"])
                        qty = int(rules.position_size(equity, px))
                        if qty < 1:
                            log.info(f"{sym}: one share (€{px:,.2f}) is more than 10% of the account — skipped")
                            continue
                        place_bracket(ib, contract, qty, px, get_tick(ib, contract, px), state)
                        n_open += 1
                        state["entries_today"] += 1
                        L.save_state(STATE_FILE, state)

                stopper.wait(LOOP_SEC, sleeper=ib.sleep, beat=beat)

            except (SystemExit, KeyboardInterrupt):
                raise
            except ConnectionError as e:
                log.error(f"🔌 {e} Retrying in 60 s.")
                ib = None
                stopper.wait(60, beat=beat)
            except Exception as e:
                log.error(f"💥 {e}", exc_info=True)
                if ib is not None and not ib.isConnected():
                    log.warning("Lost the connection to IB Gateway. Reconnecting in 60 s.")
                    ib = None
                stopper.wait(60, beat=beat)
        log.info(f"🛑 Stopped safely ({stopper.reason or 'requested'}). "
                 "Take profits and stops already at IBKR stay active.")
    except KeyboardInterrupt:
        log.info("Stopped by you (Ctrl+C). Take profits and stops already at IBKR stay active.")
    finally:
        L.save_state(STATE_FILE, state)
        if ib is not None and ib.isConnected():
            ib.disconnect()


if __name__ == "__main__":
    if "--kill" in sys.argv:
        kill_switch()
    else:
        run()
