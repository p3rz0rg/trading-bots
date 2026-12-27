"""
etf_logic.py — Pure helpers for the ETF bot (Interactive Brokers, Xetra).
No broker or network imports here, so everything is unit-testable.

Why UCITS ETFs: EU retail investors cannot buy US-listed ETFs (SPY, QQQ, ...)
because of the PRIIPs/KID rules. Each US ETF the old bot traded is mapped to
the European (UCITS) version that tracks the same index, traded in EUR on Xetra.
"""
import json
import math
import os
from datetime import datetime, time as dtime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from zoneinfo import ZoneInfo

# ── Universe ────────────────────────────────────────────────
# symbol: IBKR/Xetra ticker. Check any ISIN on justetf.com before going live.
UNIVERSE = {
    "SXR8": {"name": "iShares Core S&P 500",          "isin": "IE00B5BMR087", "mirrors": "SPY"},
    "SXRV": {"name": "iShares Nasdaq 100",            "isin": "IE00B53SZB19", "mirrors": "QQQ"},
    "ZPRR": {"name": "SPDR Russell 2000 Small Cap",   "isin": "IE00BJ38QD84", "mirrors": "IWM"},
    "QDVE": {"name": "iShares S&P 500 Info Tech",     "isin": "IE00B3WJKG14", "mirrors": "XLK"},
    "QDVG": {"name": "iShares S&P 500 Health Care",   "isin": "IE00B43HR379", "mirrors": "XLV"},
    "QDVF": {"name": "iShares S&P 500 Energy",        "isin": "IE00B42NKQ00", "mirrors": "XLE"},
}
BENCHMARK = "SXR8"          # plays the role SPY had: relative strength is measured against it

# Wider list for `scanner.py --market stocks` (scan only, never traded automatically)
SCAN_UNIVERSE = list(UNIVERSE) + [
    "EUNL",   # iShares Core MSCI World
    "IS3N",   # iShares Core MSCI EM IMI
    "VWCE",   # Vanguard FTSE All-World
    "EXSA",   # iShares STOXX Europe 600
    "EXS1",   # iShares Core DAX
    "SXR7",   # iShares Core MSCI EMU
    "IUSN",   # iShares MSCI World Small Cap
]

IB_CURRENCY       = "EUR"
IB_PRIMARY_EXCH   = "IBIS2"      # IBKR's code for the Xetra ETF segment
XETRA_TZ          = ZoneInfo("Europe/Berlin")
XETRA_OPEN        = dtime(9, 0)
XETRA_CLOSE       = dtime(17, 30)


def yahoo_ticker(symbol: str) -> str:
    """Xetra listings on Yahoo Finance end in .DE (e.g. SXR8.DE)."""
    return f"{symbol}.DE"


# ── Market hours ────────────────────────────────────────────
def is_xetra_open(now_utc: datetime) -> bool:
    """Xetra continuous trading: Mon–Fri 09:00–17:30 Berlin time.
    Exchange holidays are not modelled: on those days orders simply don't fill."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    local = now_utc.astimezone(XETRA_TZ)
    if local.weekday() >= 5:
        return False
    return XETRA_OPEN <= local.time() < XETRA_CLOSE


# ── Prices and ticks ────────────────────────────────────────
def tick_for_price(price: float, increments: list[tuple[float, float]],
                   default: float = 0.01) -> float:
    """Pick the valid price step for a price from IBKR's market rule:
    increments = [(low_edge, increment), ...]."""
    best = None
    for low_edge, inc in sorted(increments):
        if price >= low_edge:
            best = inc
    return best if best else default


def round_price(price: float, tick: float, mode: str = "nearest") -> float:
    """Round a price to a valid tick. mode: 'down', 'up' or 'nearest'.
    Uses Decimal so 0.1 + 0.2 style float errors can't produce invalid prices."""
    if tick <= 0:
        raise ValueError("tick must be positive")
    p, t = Decimal(str(price)), Decimal(str(tick))
    rounding = {"down": ROUND_FLOOR, "up": ROUND_CEILING, "nearest": ROUND_HALF_UP}[mode]
    steps = (p / t).quantize(Decimal(1), rounding=rounding)
    return float(steps * t)


def bracket_prices(entry: float, tp_pct: float, sl_pct: float, tick: float) -> tuple[float, float, float]:
    """Entry limit (rounded down), take-profit (rounded up, so it is never
    less than tp_pct) and stop (rounded down, so it is never tighter than sl_pct)."""
    e = round_price(entry, tick, "down")
    tp = round_price(e * (1 + tp_pct), tick, "up")
    sl = round_price(e * (1 - sl_pct), tick, "down")
    return e, tp, sl


# ── Account safety ──────────────────────────────────────────
def account_mode_ok(paper: bool, account_id: str) -> tuple[bool, str]:
    """IBKR paper accounts start with 'DU' (or 'DF'). Refuse to run if the
    .env PAPER setting doesn't match the account IB Gateway is logged into."""
    is_paper_account = account_id.upper().startswith(("DU", "DF"))
    if paper and not is_paper_account:
        return False, (f"PAPER=true but IB Gateway is logged into LIVE account {account_id}. "
                       "Log into the paper account in IB Gateway, or set PAPER=false deliberately.")
    if not paper and is_paper_account:
        return False, (f"PAPER=false but IB Gateway is logged into PAPER account {account_id}. "
                       "Log into your live account, or set PAPER=true.")
    return True, "ok"


# ── Fear gauge fallback ─────────────────────────────────────
def realized_vol_proxy(closes: list[float], window: int = 20, premium: float = 4.0) -> float | None:
    """Rough stand-in for the VIX when it can't be downloaded: annualised
    volatility of the last `window` daily returns, in percent, plus a
    `premium` (the VIX usually sits a few points above realised volatility).
    Returns None if there isn't enough data."""
    if len(closes) < window + 1:
        return None
    recent = closes[-(window + 1):]
    rets = [math.log(b / a) for a, b in zip(recent, recent[1:]) if a > 0 and b > 0]
    if len(rets) < window:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252) * 100 + premium


# ── Journal reasons ─────────────────────────────────────────
def fill_reason(side: str, order_type: str | None) -> str:
    """Label a fill for the trade journal. side is IBKR's 'BOT' or 'SLD'."""
    if side.upper() in ("BOT", "BUY"):
        return "ENTRY"
    ot = (order_type or "").upper()
    if ot == "LMT":
        return "TP"
    if ot in ("STP", "STP LMT", "TRAIL"):
        return "SL"
    return "EXIT (manual, VIX rule or kill switch)"


# ── Persistent state (survives restarts) ────────────────────
DEFAULT_STATE = {
    "last_trade": {},          # symbol -> ISO time of last entry fill (cooldown)
    "journaled_execs": [],     # IBKR execution ids already written to the journal
    "reduced_on": {},          # symbol -> ISO date it was halved by the VIX rule
    "exit_all_on": None,       # ISO date the VIX >= 40 exit ran
    "day": None,               # ISO date of day_start_equity
    "day_start_equity": None,
    "managed": [],             # symbols the bot itself bought; it never touches anything else
    "entries_day": None,       # ISO date for entries_today
    "entries_today": 0,        # Rule 3: new entries placed today (max 2, same as the crypto bot)
}
MAX_EXEC_IDS = 1000


def load_state(path: str) -> dict:
    state = json.loads(json.dumps(DEFAULT_STATE))
    if os.path.exists(path):
        try:
            with open(path) as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                state.update({k: v for k, v in saved.items() if k in DEFAULT_STATE})
        except (OSError, ValueError):
            pass   # corrupt file → start fresh rather than crash
    return state


def save_state(path: str, state: dict) -> None:
    """Atomic write: a crash mid-write can't leave a half-written file."""
    state = dict(state)
    state["journaled_execs"] = list(state.get("journaled_execs", []))[-MAX_EXEC_IDS:]
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2, default=str)
    os.replace(tmp, path)


def split_positions(positions: dict, managed: list) -> tuple[dict, dict]:
    """Separate positions the bot opened from ones you hold yourself.
    The bot only ever manages, halves or sells its own positions."""
    mine = {s: v for s, v in positions.items() if s in managed}
    foreign = {s: v for s, v in positions.items() if s not in managed}
    return mine, foreign


def days_since(iso_time: str | None, now: datetime) -> int:
    """Whole days since an ISO timestamp; 9999 if never."""
    if not iso_time:
        return 9999
    then = datetime.fromisoformat(iso_time)
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - then).days
