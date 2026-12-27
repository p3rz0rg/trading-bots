"""
rules.py — Shared strategy rules for both bots.
Pure functions, no exchange dependencies → fully unit-testable.

RULES (Non-negotiable):
  Rule 1 → Take profit at +1% (default; each bot can set its own in .env)
  Rule 2 → Max 10% of portfolio per position
  Rule 3 → No overtrading: cooldown + daily trade cap
  Rule 4 → Daily loss circuit breaker at -2% (the one you forgot!)
"""
from datetime import datetime

# ── Rule constants ──────────────────────────────────────────
TAKE_PROFIT_PCT      = 0.01    # Rule 1
MAX_POSITION_PCT     = 0.10    # Rule 2
STOP_LOSS_PCT        = 0.005   # 0.5% → 2:1 reward:risk
COOLDOWN_CANDLES     = 6       # Rule 3 (SOL: 6 × 4h = 24h)
MAX_TRADES_PER_DAY   = 2       # Rule 3
DAILY_LOSS_LIMIT_PCT = 0.02    # Rule 4: halt bot at -2% day
VIX_NO_ENTRY         = 25      # ETF bot: no entries above this
VIX_REDUCE           = 30      # ETF bot: halve positions
VIX_EXIT_ALL         = 40      # ETF bot: go to cash


def position_size(portfolio_value: float, price: float) -> float:
    """Rule 2: qty such that position value ≤ 10% of portfolio."""
    if portfolio_value <= 0 or price <= 0:
        return 0.0
    return round((portfolio_value * MAX_POSITION_PCT) / price, 4)


def should_take_profit(entry: float, current: float, tp: float = TAKE_PROFIT_PCT) -> bool:
    """Rule 1: exit once the gain reaches tp (default +1%)."""
    return (current - entry) / entry >= tp


def should_stop_loss(entry: float, current: float, sl: float = STOP_LOSS_PCT) -> bool:
    """Exit once the loss reaches sl (default -0.5%)."""
    return (entry - current) / entry >= sl


def parse_pct(value, default: float, low: float = 0.1, high: float = 10.0) -> float:
    """Read a percentage setting from .env, e.g. '1' or '1.5' (meaning %),
    and return it as a fraction (0.01, 0.015). Anything missing, unreadable
    or outside low..high percent falls back to the default."""
    try:
        pct = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return default
    if not (low <= pct <= high):
        return default
    return pct / 100


def round_down(value: float, decimals: int) -> float:
    """Round down to a number of decimals (for order sizes: never buy more than allowed)."""
    from decimal import Decimal, ROUND_FLOOR
    q = Decimal(1).scaleb(-int(decimals))
    return float(Decimal(str(value)).quantize(q, rounding=ROUND_FLOOR))


def cooldown_clear(last_trade: datetime, now: datetime,
                   candle_hours: float = 4.0,
                   candles: int = COOLDOWN_CANDLES) -> bool:
    """Rule 3: enough time since last trade?"""
    return (now - last_trade).total_seconds() / 3600 >= candles * candle_hours


def daily_cap_ok(trades_today: int) -> bool:
    """Rule 3: below the daily trade ceiling?"""
    return trades_today < MAX_TRADES_PER_DAY


def circuit_breaker_tripped(day_start_equity: float, current_equity: float) -> bool:
    """Rule 4: True → HALT trading for the rest of the day."""
    if day_start_equity <= 0:
        return False
    return (day_start_equity - current_equity) / day_start_equity >= DAILY_LOSS_LIMIT_PCT


def sol_entry_ok(ema9, ema21, ema50, rsi, macd, macd_sig, vol_ratio, close, bb_mid) -> bool:
    """SOL bot: ALL conditions must be true."""
    return (
        ema9 > ema21 > ema50
        and 45 < rsi < 65
        and macd > macd_sig
        and vol_ratio > 1.5
        and close > bb_mid
    )


def vix_action(vix: float) -> str:
    """ETF bot risk regime from VIX."""
    if vix >= VIX_EXIT_ALL:
        return "EXIT_ALL"
    if vix >= VIX_REDUCE:
        return "REDUCE"
    if vix >= VIX_NO_ENTRY:
        return "NO_ENTRY"
    return "OK"


def etf_entry_ok(ema21, ema50, rsi, vix, rel_strength_vs_spy,  # "spy" = the benchmark ETF (SXR8)
                 days_since_last: int, open_positions: int,
                 max_open: int = 4, cooldown_days: int = 2) -> bool:
    """ETF bot: ALL conditions must be true."""
    return (
        ema21 > ema50
        and 40 < rsi < 60
        and vix_action(vix) == "OK"
        and rel_strength_vs_spy > 0
        and days_since_last >= cooldown_days
        and open_positions < max_open
    )


# ── Multi-pair crypto bot rules ─────────────────────────────
MAX_OPEN_CRYPTO      = 3         # global cap across ALL pairs
MIN_24H_VOLUME_USD   = 5_000_000 # liquidity floor: 5M/day minimum, in the quote currency (EUR or USD)
MAX_SPREAD_PCT       = 0.002     # 0.2% max bid/ask spread


def liquidity_ok(volume_24h_usd: float, bid: float, ask: float) -> bool:
    """Liquidity filter: never touch thin markets.
    Requires healthy 24h dollar volume AND a tight spread."""
    if volume_24h_usd < MIN_24H_VOLUME_USD:
        return False
    if bid <= 0 or ask <= 0 or ask < bid:
        return False
    spread = (ask - bid) / ((ask + bid) / 2)
    return spread <= MAX_SPREAD_PCT


def crypto_slots_available(open_positions: int) -> bool:
    """Global position cap across all crypto pairs."""
    return open_positions < MAX_OPEN_CRYPTO


# ── Fees vs. targets ────────────────────────────────────────
KRAKEN_FEE_PCT = 0.008   # Kraken Pro tier 1 taker fee since 9 July 2026 (maker 0.40%)


def breakeven_win_rate(tp: float, sl: float, fee_per_side: float) -> float | None:
    """Share of trades that must win for a strategy to break even after fees,
    with fees as a fraction of the order paid on entry and exit.
    None means a winning trade still loses money: no win rate is enough."""
    win = tp - 2 * fee_per_side
    loss = sl + 2 * fee_per_side
    if win <= 0:
        return None
    return loss / (win + loss)


def fee_warning(tp: float, sl: float, fee_per_side: float) -> str | None:
    """A plain-language warning when fees eat most or all of the take profit."""
    be = breakeven_win_rate(tp, sl, fee_per_side)
    if be is None:
        return (f"Fees ({fee_per_side*100:.2f}% each way, {2*fee_per_side*100:.2f}% round trip) "
                f"are larger than the +{tp*100:g}% take profit: every 'winning' trade loses money. "
                "Raise the take profit or use a cheaper fee tier before trading live.")
    if be > 0.70:
        return (f"After fees you'd need to win {be*100:.0f}% of trades just to break even "
                f"(+{tp*100:g}% target, -{sl*100:g}% stop, {fee_per_side*100:.2f}% fee each way).")
    return None
