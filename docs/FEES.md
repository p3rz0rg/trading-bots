# How the fee calculator works

[`fee-calculator.xlsx`](fee-calculator.xlsx) shows what one trade earns or loses after fees, on each exchange and at different account sizes. Open it in Excel, LibreOffice or Google Sheets. Change any **input** at the top (cells B2 to B11) and every table updates.

It answers one question: **with these settings and these fees, can the bot make money at all, and how often does it have to be right?**

The numbers are a calculation, not a prediction. They don't know how often your trades will win. That's what paper trading tells you: compare its win rate with the "win rate needed" lines here.

> Fees change. The file uses the fees in force when it was made: Kraken Pro tier 1 since 9 July 2026, Bitvavo's entry tier on EUR markets, and IBKR Tiered pricing on Xetra. Check each exchange's fee page and update the inputs.

---

## Sheet 1: "By deposit"

### Inputs

| Cell | Input | Default | Where it comes from |
|---|---|---|---|
| B2 | Deposit per account | €50 | Your own number. The column "Your deposit (B2)" follows it |
| B3 | Max per position (Rule 2) | 10% | `MAX_POSITION_PCT` in `rules.py` |
| B4 | Take profit | 1% | `CRYPTO_TAKE_PROFIT_PCT` / `ETF_TAKE_PROFIT_PCT` in `.env` |
| B5 | Stop loss | 0.5% | `CRYPTO_STOP_LOSS_PCT` / `ETF_STOP_LOSS_PCT` in `.env` |
| B6 | Kraken fee per side | 0.80% | Kraken Pro tier 1 taker (maker: 0.40%) |
| B7 | Bitvavo fee per side | 0.25% | Bitvavo entry-tier taker on EUR markets (maker: 0.15%) |
| B8 | IBKR minimum fee per order | €1.25 | IBKR Tiered, Xetra |
| B9 | IBKR exchange + clearing fees | €0.15 | About this much per order on Xetra |
| B10 | IBKR commission rate | 0.05% | IBKR Tiered, Xetra (applies above €2,500) |
| B11 | Daily loss limit (Rule 4) | 2% | `DAILY_LOSS_LIMIT_PCT` in `rules.py` |

"Taker" means an order that fills straight away; "maker" means one that waits in the order book. The crypto bot buys at the ask price, which fills straight away, so the taker fee is the honest default. To see the maker case, put the maker fee in B6 or B7.

### The crypto tables (Kraken and Bitvavo)

Both work the same way; only the fee differs (B6 for Kraken, B7 for Bitvavo). Each column is one account size. Below, "fee" means B6 or B7.

| Row | Formula | In words |
|---|---|---|
| Deposit | `=$B$2`, or a fixed €50 / €100 / €1,000 / €10,000 | The account size for this column |
| Trade size | `= deposit × B3` | Rule 2: one position is 10% of the account |
| Profit at the take profit | `= trade × B4` | What the price move earns before fees |
| Fee on the buy | `= trade × fee` | |
| Fee on the sell | `= trade × (1 + B4) × fee` | The sell is worth 1% more, so its fee is too |
| A "winning" trade, after fees | `= profit − buy fee − sell fee` | **Negative means fees eat the whole target** |
| A losing trade, after fees | `= −(trade × B5) − buy fee − trade × (1 − B5) × fee` | The stop's loss plus both fees |
| Win rate needed to break even | `= IF(win ≤ 0, "impossible", −loss ÷ (win − loss))` | See below |
| Most the bot can lose in a day | `= −deposit × B11` | Rule 4: no new entries after a −2% day |

Because crypto fees are a **percentage**, the win rate needed is the same in every column. A bigger account doesn't fix a fee problem; only a lower fee or a wider target does.

### The IBKR table

IBKR charges a percentage with a **minimum per order**, so here the account size matters.

| Row | Formula | In words |
|---|---|---|
| Trade size | `= deposit × B3` | 10% of the account |
| Fee per order | `= MAX(B8, trade × B10) + B9` | The €1.25 minimum applies to any order under €2,500 |
| Fees for buy + sell | `= 2 × fee per order` | |
| Fees as a share of the trade | `= fees ÷ trade` | 56% of a €5 trade, 0.3% of a €1,000 trade |
| Profit at the take profit | `= trade × B4` | |
| A "winning" trade, after fees | `= profit − fees` | |
| Win rate needed to break even | `= IF(win ≤ 0, "impossible", (trade × B5 + fees) ÷ (win + trade × B5 + fees))` | |

The IBKR table also hides a second limit that a formula can't show: the bot buys **whole shares**, so it skips any ETF where one share costs more than the trade size.

### Where "win rate needed" comes from

If a share *p* of trades win and the rest lose, the strategy breaks even when

    p × (what a win earns) = (1 − p) × (what a loss costs)

Solving for *p*:

    p = loss ÷ (win + loss)

(The sheet writes the losing trade as a negative number, which is why the crypto formula reads `−loss ÷ (win − loss)`.) If a "winning" trade already loses money after fees, no win rate can break even, and the sheet says **impossible**.

The bot uses the same formula: `rules.breakeven_win_rate()` in `rules.py`, which also prints the startup fee warning. The tests in `test_bots.py` check it against the numbers in this file.

### Results with the default inputs

| | €50 | €100 | €1,000 | €10,000 |
|---|---|---|---|---|
| Kraken: "winning" trade | −€0.03 | −€0.06 | −€0.61 | −€6.08 |
| Kraken: win rate needed | impossible | impossible | impossible | impossible |
| Bitvavo: "winning" trade | +€0.02 | +€0.05 | +€0.50 | +€4.98 |
| Bitvavo: win rate needed | ≈ 67% | ≈ 67% | ≈ 67% | ≈ 67% |
| IBKR: "winning" trade | −€2.75 | −€2.70 | −€1.80 | +€7.20 |
| IBKR: win rate needed | impossible | impossible | impossible | ≈ 52% |

With maker fees on Bitvavo (0.15% in B7), the crypto win rate needed drops to about 53%.

## Sheet 2: "What to do instead"

The options for a small account side by side: paper trading (free), small live amounts, the Bitvavo option and IBKR's ETF savings plan. It has no formulas.

---

Not financial advice. The calculator shows costs; it can't tell you whether a strategy works.
