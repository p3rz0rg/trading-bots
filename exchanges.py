"""
exchanges.py — the crypto bot's connection to an exchange: Kraken or Bitvavo.

The bot's rules don't change with the exchange. Only how it fetches prices and
places orders does, and that lives here. Pick one in .env:

    CRYPTO_EXCHANGE=kraken    # default
    CRYPTO_EXCHANGE=bitvavo   # lower fees: suits small accounts

Both offer the same methods, so crypto_bot.py, scanner.py and reconcile.py
work with either. Each exchange's rounding rules (decimals, tick size, minimum
order) are loaded from the exchange itself and applied before an order is sent.

Bitvavo is reached with Python's standard library (urllib, hmac), so it needs
no extra package. Its API: https://docs.bitvavo.com
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP

import pandas as pd

NAMES = ("kraken", "bitvavo")

# Kraken names the same currency two ways (legacy "ZEUR", newer "EUR")
KRAKEN_QUOTE_CODES = {"EUR": ("ZEUR", "EUR"), "USD": ("ZUSD", "USD")}


def exchange_name() -> str:
    name = os.getenv("CRYPTO_EXCHANGE", "kraken").strip().lower()
    return name if name in NAMES else "kraken"


def get(name: str | None = None, transport=None):
    """The exchange chosen in .env (or by name). `transport` is for tests."""
    name = (name or exchange_name()).lower()
    if name == "bitvavo":
        return Bitvavo(transport=transport)
    return Kraken(api=transport)


# ── Rounding helpers (shared) ───────────────────────────────
def round_down(value: float, decimals: int) -> float:
    q = Decimal(1).scaleb(-int(decimals))
    return float(Decimal(str(value)).quantize(q, rounding=ROUND_FLOOR))


def round_to_tick(price: float, tick: float) -> float:
    """Nearest multiple of the tick size, without float artefacts."""
    t = Decimal(str(tick))
    n = (Decimal(str(price)) / t).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return float(n * t)


def round_significant(price: float, digits: int) -> float:
    """Round to a number of significant digits (Bitvavo's older price rule)."""
    d = Decimal(str(price))
    if d == 0:
        return 0.0
    shift = digits - d.adjusted() - 1
    return float(d.quantize(Decimal(1).scaleb(-shift), rounding=ROUND_HALF_UP))


def fmt(x: float) -> str:
    """A number as an exchange wants it: plain decimal text, no exponent."""
    s = format(Decimal(str(x)).normalize(), "f")
    return s if s not in ("-0", "") else "0"


class Exchange:
    name = "?"
    default_fee = 0.008          # per side, as a fraction
    call_delay = 1.1             # seconds between public calls in loops
    min_quote_default = 0.0

    def __init__(self):
        self.info: dict = {}     # pair -> rounding rules and base asset

    # rounding, using self.info filled by markets()
    def rules_for(self, pair: str) -> dict:
        return self.info.get(pair, {"price_dec": 2, "tick": None, "lot_dec": 8,
                                    "ordermin": 0.0, "min_quote": self.min_quote_default, "base": ""})

    def round_price(self, pair: str, price: float) -> float:
        r = self.rules_for(pair)
        if r.get("tick"):
            return round_to_tick(price, r["tick"])
        if r.get("sig"):
            return round_significant(price, r["sig"])
        return round(price, int(r.get("price_dec", 2)))

    def round_qty(self, pair: str, qty: float) -> float:
        return round_down(qty, int(self.rules_for(pair).get("lot_dec", 8)))

    def too_small(self, pair: str, qty: float, price: float) -> bool:
        r = self.rules_for(pair)
        return qty <= 0 or qty < r.get("ordermin", 0) or qty * price < r.get("min_quote", 0)


# ── Kraken ──────────────────────────────────────────────────
class Kraken(Exchange):
    name = "kraken"
    default_fee = 0.008          # tier 1 taker since 9 July 2026 (maker 0.40%)
    call_delay = 1.1             # Kraken public API: about 1 call a second

    def __init__(self, api=None):
        super().__init__()
        if api is None:
            import krakenex
            api = krakenex.API()
            api.key = (os.getenv("KRAKEN_API_KEY") or "").strip()
            api.secret = (os.getenv("KRAKEN_SECRET_KEY") or "").strip()
        self.api = api

    def check_keys(self):
        import base64
        import binascii
        if not self.api.key or not self.api.secret:
            raise SystemExit("❌ KRAKEN_API_KEY / KRAKEN_SECRET_KEY missing from .env")
        try:
            base64.b64decode(self.api.secret, validate=True)
        except (binascii.Error, ValueError):
            raise SystemExit(
                "❌ KRAKEN_SECRET_KEY is not a valid Kraken private key.\n"
                "   It should be ~88 characters, often ending in '=='.\n"
                "   Common causes: a different exchange's secret pasted here, a character\n"
                "   missing from the copy, or quotes/spaces around it. Generate a new key on\n"
                "   Kraken (Settings → API) and paste the 'Private Key' value.")

    def _private(self, method: str, data: dict | None = None) -> dict:
        r = self.api.query_private(method, data or {})
        if r.get("error"):
            raise RuntimeError(f"Kraken {method}: {r['error']}")
        return r.get("result", {})

    def markets(self, quote: str) -> list[str]:
        resp = self.api.query_public("AssetPairs")
        pairs = []
        for k, v in resp["result"].items():
            if v.get("quote") in KRAKEN_QUOTE_CODES.get(quote, ()) and ".d" not in k \
                    and not v.get("altname", "").endswith(".d"):
                pairs.append(k)
                self.info[k] = {"price_dec": int(v.get("pair_decimals", 2)), "tick": None,
                                "lot_dec": int(v.get("lot_decimals", 8)),
                                "ordermin": float(v.get("ordermin", 0) or 0),
                                "min_quote": float(v.get("costmin", 0) or 0),
                                "base": v.get("base", "")}
        return pairs

    def tickers(self, pairs: list[str]) -> list[dict]:
        tick = self.api.query_public("Ticker", {"pair": ",".join(pairs[:200])})
        rows = []
        for pair, t in tick["result"].items():
            price = float(t["c"][0])
            rows.append({"pair": pair, "price": price, "vol": float(t["v"][1]) * price,
                         "bid": float(t["b"][0]), "ask": float(t["a"][0])})
        return rows

    def candles(self, pair: str, minutes: int = 240) -> pd.DataFrame:
        ohlc = self.api.query_public("OHLC", {"pair": pair, "interval": minutes})
        raw = [v for k, v in ohlc["result"].items() if k != "last"][0]
        df = pd.DataFrame(raw, columns=["time", "open", "high", "low", "close", "vwap", "volume", "count"])
        df[["close", "volume"]] = df[["close", "volume"]].astype(float)
        return df[["time", "close", "volume"]].reset_index(drop=True)

    def book(self, pair: str) -> tuple[float, float]:
        t = self.api.query_public("Ticker", {"pair": pair})
        tk = list(t["result"].values())[0]
        return float(tk["b"][0]), float(tk["a"][0])

    def balances(self) -> dict:
        return {k: float(v) for k, v in self._private("Balance").items()}

    def quote_balance(self, quote: str) -> float:
        b = self.balances()
        return sum(b.get(code, 0.0) for code in KRAKEN_QUOTE_CODES.get(quote, (quote,)))

    @staticmethod
    def asset_balance(balances: dict, base: str) -> float | None:
        """Kraken names some assets two ways (XXBT / XBT) and shows flexible-earn
        balances with a .F suffix; all of them count. None if absent."""
        if not base:
            return None
        names = {base}
        if len(base) == 4 and base[0] in "XZ":
            names.add(base[1:])
        names |= {f"{n}.F" for n in list(names)}
        found = [float(balances[k]) for k in balances if k in names]
        return sum(found) if found else None

    def limit_order(self, pair: str, side: str, qty: float, price: float) -> str:
        r = self._private("AddOrder", {"pair": pair, "type": side, "ordertype": "limit",
                                       "price": fmt(price), "volume": fmt(qty)})
        return r["txid"][0]

    def get_order(self, pair: str, order_id: str) -> dict:
        o = self._private("QueryOrders", {"txid": order_id}).get(order_id, {})
        filled = float(o.get("vol_exec", 0) or 0)
        return {"done": o.get("status") in ("closed", "canceled", "expired"),
                "filled": filled, "avg": float(o.get("price", 0) or 0)}

    def cancel(self, pair: str, order_id: str):
        self.api.query_private("CancelOrder", {"txid": order_id})

    def market_sell(self, pair: str, qty: float) -> str:
        r = self._private("AddOrder", {"pair": pair, "type": "sell", "ordertype": "market",
                                       "volume": fmt(qty)})
        return r["txid"][0]

    def cancel_all(self) -> int:
        open_ = self._private("OpenOrders").get("open", {})
        for txid in open_:
            self.api.query_private("CancelOrder", {"txid": txid})
        return len(open_)


# ── Bitvavo ─────────────────────────────────────────────────
class BitvavoError(RuntimeError):
    def __init__(self, code, message, status=None):
        super().__init__(f"Bitvavo error {code}: {message}")
        self.code, self.status = code, status


class UrllibTransport:
    """Sends one HTTP request. Returns (status, parsed JSON)."""

    def __call__(self, method: str, url: str, headers: dict, body: str | None):
        req = urllib.request.Request(url, method=method, headers=headers,
                                     data=body.encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, {"errorCode": e.code, "error": e.reason}


class Bitvavo(Exchange):
    name = "bitvavo"
    default_fee = 0.0025         # entry tier taker on EUR markets (maker 0.15%)
    call_delay = 0.2             # 1000 weight points a minute; a candle request costs 1
    base_url = "https://api.bitvavo.com/v2"
    min_quote_default = 5.0

    def __init__(self, transport=None, key=None, secret=None, operator_id=None, clock=time.time):
        super().__init__()
        self.transport = transport or UrllibTransport()
        self.key = (key if key is not None else os.getenv("BITVAVO_API_KEY") or "").strip()
        self.secret = (secret if secret is not None else os.getenv("BITVAVO_API_SECRET") or "").strip()
        raw = operator_id if operator_id is not None else os.getenv("BITVAVO_OPERATOR_ID", "1001")
        try:
            self.operator_id = int(str(raw).strip())
        except ValueError:
            self.operator_id = 1001
        self.clock = clock

    def check_keys(self):
        if not self.key or not self.secret:
            raise SystemExit("❌ BITVAVO_API_KEY / BITVAVO_API_SECRET missing from .env")
        if any(c.isspace() or c in "\"'" for c in self.key + self.secret):
            raise SystemExit("❌ The Bitvavo key or secret contains spaces or quotes. "
                             "Paste them into .env exactly as Bitvavo showed them.")

    def signature(self, timestamp: int, method: str, path: str, body: str) -> str:
        """HMAC-SHA256 hex of timestamp + method + path (with /v2 and query) + body."""
        msg = f"{timestamp}{method}{path}{body}"
        return hmac.new(self.secret.encode(), msg.encode(), hashlib.sha256).hexdigest()

    def _request(self, method: str, endpoint: str, params: dict | None = None,
                 body: dict | None = None, signed: bool = False):
        query = ("?" + urllib.parse.urlencode(params)) if params else ""
        path = "/v2" + endpoint + query
        body_text = json.dumps(body, separators=(",", ":")) if body is not None else ""
        headers = {"Content-Type": "application/json"}
        if signed:
            ts = int(self.clock() * 1000)
            headers.update({
                "Bitvavo-Access-Key": self.key,
                "Bitvavo-Access-Signature": self.signature(ts, method, path, body_text),
                "Bitvavo-Access-Timestamp": str(ts),
                "Bitvavo-Access-Window": "10000",
            })
        status, data = self.transport(method, self.base_url + endpoint + query, headers,
                                      body_text if body is not None else None)
        if isinstance(data, dict) and "errorCode" in data:
            raise BitvavoError(data.get("errorCode"), data.get("error", "unknown error"), status)
        if status and status >= 400:
            raise BitvavoError(status, "HTTP error", status)
        return data

    def markets(self, quote: str) -> list[str]:
        pairs = []
        for m in self._request("GET", "/markets") or []:
            if m.get("quote") != quote or m.get("status") != "trading":
                continue
            if "limit" not in (m.get("orderTypes") or ["limit"]):
                continue
            pair = m["market"]
            pairs.append(pair)
            self.info[pair] = {"tick": float(m.get("tickSize") or 0) or None, "price_dec": 8,
                               "sig": int(m.get("pricePrecision") or 0) or None,   # older rule
                               "lot_dec": int(m.get("quantityDecimals", 8)),
                               "ordermin": float(m.get("minOrderInBaseAsset", 0) or 0),
                               "min_quote": float(m.get("minOrderInQuoteAsset", self.min_quote_default) or 0),
                               "base": m.get("base", "")}
        return pairs

    def tickers(self, pairs: list[str]) -> list[dict]:
        wanted = set(pairs)
        rows = []
        data = self._request("GET", "/ticker/24h")
        for t in data if isinstance(data, list) else [data]:
            if t.get("market") not in wanted:
                continue
            try:
                bid, ask, last = float(t["bid"]), float(t["ask"]), float(t["last"])
                vol = float(t.get("volumeQuote") or 0)
            except (KeyError, TypeError, ValueError):
                continue             # a market with no trades or no book today
            rows.append({"pair": t["market"], "price": last, "vol": vol, "bid": bid, "ask": ask})
        return rows

    def candles(self, pair: str, minutes: int = 240) -> pd.DataFrame:
        interval = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 120: "2h", 240: "4h",
                    360: "6h", 480: "8h", 720: "12h", 1440: "1d"}.get(minutes, "4h")
        raw = self._request("GET", f"/{pair}/candles", {"interval": interval, "limit": 720}) or []
        rows = []
        for c in raw:                # documented as objects; long served as arrays
            if isinstance(c, dict):
                rows.append((c["timestamp"], float(c["close"]), float(c["volume"])))
            else:
                rows.append((c[0], float(c[4]), float(c[5])))
        rows.reverse()               # Bitvavo sends newest first; the indicators need oldest first
        return pd.DataFrame(rows, columns=["time", "close", "volume"])

    def book(self, pair: str) -> tuple[float, float]:
        data = self._request("GET", "/ticker/book", {"market": pair})
        t = data[0] if isinstance(data, list) else data
        return float(t["bid"]), float(t["ask"])

    def balances(self) -> dict:
        out = {}
        for b in self._request("GET", "/balance", signed=True) or []:
            out[b["symbol"]] = float(b.get("available", 0) or 0) + float(b.get("inOrder", 0) or 0)
        return out

    def quote_balance(self, quote: str) -> float:
        return self.balances().get(quote, 0.0)

    @staticmethod
    def asset_balance(balances: dict, base: str) -> float | None:
        if not base or base not in balances:
            return None
        return float(balances[base])

    def limit_order(self, pair: str, side: str, qty: float, price: float) -> str:
        o = self._request("POST", "/order", body={
            "market": pair, "side": side, "orderType": "limit",
            "amount": fmt(qty), "price": fmt(price),
            "operatorId": self.operator_id}, signed=True)
        return o["orderId"]

    def get_order(self, pair: str, order_id: str) -> dict:
        o = self._request("GET", "/order", {"market": pair, "orderId": order_id}, signed=True)
        filled = float(o.get("filledAmount", 0) or 0)
        quote = float(o.get("filledAmountQuote", 0) or 0)
        return {"done": o.get("status") in ("filled", "canceled", "expired"),
                "filled": filled, "avg": quote / filled if filled else 0.0}

    def cancel(self, pair: str, order_id: str):
        """Cancel an open order. If Bitvavo refuses because the order has just
        filled (or was already cancelled), that's fine: the caller reads the
        order's final state next. Any other refusal is raised."""
        try:
            self._request("DELETE", "/order", {"market": pair, "orderId": order_id,
                                                "operatorId": self.operator_id}, signed=True)
        except BitvavoError:
            if not self.get_order(pair, order_id)["done"]:
                raise

    def market_sell(self, pair: str, qty: float) -> str:
        o = self._request("POST", "/order", body={
            "market": pair, "side": "sell", "orderType": "market",
            "amount": fmt(qty), "operatorId": self.operator_id}, signed=True)
        return o["orderId"]

    def cancel_all(self) -> int:
        open_ = self._request("GET", "/ordersOpen", signed=True) or []
        for o in open_:
            self.cancel(o["market"], o["orderId"])
        return len(open_)
