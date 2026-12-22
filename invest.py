"""Practice investing: crypto and stocks at live prices, paid with test money only. No real trading."""
import csv, io, json, os, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import app, features, timorcoins
import money as fx_fees

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), symbol TEXT NOT NULL,
  side TEXT NOT NULL, qty INTEGER NOT NULL, price REAL NOT NULL, cents INTEGER NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS trades_user ON trades(user_id, symbol);
"""
# stocks: symbol -> (kind, Stooq code, name). Crypto is dynamic: the top coins by market cap from CoinGecko.
ASSETS = {
    "AAPL": ("stock", "aapl.us", "Apple"), "MSFT": ("stock", "msft.us", "Microsoft"), "GOOGL": ("stock", "googl.us", "Alphabet"),
    "AMZN": ("stock", "amzn.us", "Amazon"), "TSLA": ("stock", "tsla.us", "Tesla"), "NVDA": ("stock", "nvda.us", "Nvidia"),
    "META": ("stock", "meta.us", "Meta"), "NFLX": ("stock", "nflx.us", "Netflix"), "AMD": ("stock", "amd.us", "AMD"),
    "JPM": ("stock", "jpm.us", "JPMorgan"), "KO": ("stock", "ko.us", "Coca-Cola"), "DIS": ("stock", "dis.us", "Disney"),
    "SPY": ("stock", "spy.us", "S&P 500 ETF"), "QQQ": ("stock", "qqq.us", "Nasdaq 100 ETF"),
}
TTL, STALE, TOP = 120, 86400, 100
_cache = {}  # symbol -> (fetched, price, asof)
_meta = {}   # crypto symbol -> market data from the last good CoinGecko answer
_cfetch = [0.0]

def _gecko_rows():
    url = os.environ.get("CRYPTO_URL") or ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
          f"&per_page={TOP}&page=1&sparkline=true&price_change_percentage=24h")
    with urllib.request.urlopen(url, timeout=8) as r: rows = json.load(r)
    out = []
    for x in rows:
        sym, p = str(x.get("symbol", "")).upper(), x.get("current_price")
        if not sym or not p or float(p) <= 0: continue
        sp = ((x.get("sparkline_in_7d") or {}).get("price")) or []
        out.append({"sym": sym, "id": x.get("id"), "name": x.get("name", sym), "price": float(p), "mc": x.get("market_cap"), "vol": x.get("total_volume"),
                    "chg": x.get("price_change_percentage_24h"), "hi": x.get("high_24h"), "lo": x.get("low_24h"), "spark": [round(v, 8) for v in sp[::max(1, len(sp) // 40)]]})
    return out

def _binance_rows():
    """24h tickers of all USDT pairs from Binance's public market-data service (no account, display data only)."""
    url = os.environ.get("BINANCE_URL") or "https://data-api.binance.vision/api/v3/ticker/24hr"
    with urllib.request.urlopen(url, timeout=10) as r: j = json.load(r)
    rows = []
    for x in j:
        pair = str(x.get("symbol", ""))
        base = pair[:-4]
        if not pair.endswith("USDT") or not base.isalnum() or base in ASSETS or base.endswith(("UP", "DOWN", "BULL", "BEAR")): continue
        p, qv = float(x["lastPrice"]), float(x["quoteVolume"])
        if p <= 0 or qv <= 0: continue
        rows.append({"sym": base, "pair": pair, "price": p, "vol": qv, "chg": float(x["priceChangePercent"]),
                     "hi": float(x["highPrice"]), "lo": float(x["lowPrice"])})
    if not rows: raise ValueError("no pairs")
    rows.sort(key=lambda r: -r["vol"])
    return rows[:150]

def _crypto():
    """Binance prices/volume when reachable (CoinGecko adds names, market cap, sparklines); CoinGecko alone otherwise."""
    asof = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    b, g = _safe_list(_binance_rows), _safe_list(_gecko_rows)
    gm = {x["sym"]: x for x in g if x["sym"] not in ASSETS}
    meta, out = {}, {}
    if b:
        for x in b:
            gx = gm.get(x["sym"], {})
            out[x["sym"]] = (x["price"], asof)
            meta[x["sym"]] = {"id": gx.get("id"), "pair": x["pair"], "name": gx.get("name", x["sym"]), "mc": gx.get("mc"), "vol": x["vol"],
                              "chg": x["chg"], "hi": x["hi"], "lo": x["lo"], "spark": gx.get("spark", [])}
    else:
        for x in g:
            if x["sym"] in ASSETS or x["sym"] in out: continue
            out[x["sym"]] = (x["price"], asof)
            meta[x["sym"]] = {"id": x["id"], "pair": None, "name": x["name"], "mc": x["mc"], "vol": x["vol"], "chg": x["chg"], "hi": x["hi"], "lo": x["lo"], "spark": x["spark"]}
    if not out: raise ValueError("no crypto data")
    order = sorted(meta, key=lambda s: (meta[s]["mc"] is None, -(meta[s]["mc"] or 0), -(meta[s]["vol"] or 0)))
    for i, sym in enumerate(order): meta[sym]["rank"] = i + 1
    _meta.clear(); _meta.update(meta)
    return out

def _safe_list(f):
    try: return f()
    except Exception: return []

_live = {}  # symbol -> (fetched, ticker dict)

def live(sym):
    """Near real-time 24h ticker of one Binance pair (3 s cache); None when not available."""
    m = _meta.get(sym)
    if not m or not m.get("pair"): return None
    hit = _live.get(sym)
    if hit and time.time() - hit[0] < 3: return hit[1]
    url = (os.environ.get("TICKER_URL") or "https://data-api.binance.vision/api/v3/ticker/24hr?symbol={pair}").replace("{pair}", m["pair"])
    try:
        with urllib.request.urlopen(url, timeout=4) as r: j = json.load(r)
        t = {"price": float(j["lastPrice"]), "chg": float(j["priceChangePercent"]), "hi": float(j["highPrice"]), "lo": float(j["lowPrice"]),
             "vol": float(j["quoteVolume"]), "asof": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
        if t["price"] <= 0: return None
    except Exception:
        return None
    _live[sym] = (time.time(), t)
    return t

def _stock(sym):
    code = ASSETS[sym][1]
    url = (os.environ.get("STOCK_URL") or "https://stooq.com/q/l/?s={s}&f=sd2t2c&h&e=csv").replace("{s}", code)
    with urllib.request.urlopen(url, timeout=6) as r: rows = list(csv.reader(io.StringIO(r.read().decode())))
    _, date, tm, close = rows[1][:4]
    price = float(close)  # "N/D" (no data) raises
    if price <= 0: raise ValueError
    return {sym: (price, f"{date} {tm}")}

def _safe(f):
    try: return f()
    except Exception: return {}

def refresh_crypto():
    if time.time() - _cfetch[0] < TTL and _meta: return
    res = _safe(_crypto)
    if res:
        _cfetch[0] = time.time()
        for s, (p, asof) in res.items(): _cache[s] = (time.time(), p, asof)

def refresh(symbols):
    """Fetch what is stale. A failed provider just leaves the old (dated) price; nothing is ever invented."""
    now = time.time()
    if any(s not in ASSETS for s in symbols): refresh_crypto()
    need = [s for s in symbols if s in ASSETS and (s not in _cache or now - _cache[s][0] > TTL)]
    if not need: return
    with ThreadPoolExecutor(len(need)) as ex:
        for res in ex.map(lambda s: _safe(lambda: _stock(s)), need):
            for s, (p, asof) in res.items(): _cache[s] = (time.time(), p, asof)

def _name(sym):
    if isinstance(sym, str) and sym.startswith(timorcoins.PREFIX): return timorcoins.name(sym)
    return ASSETS[sym][2] if sym in ASSETS else _meta.get(sym, {}).get("name", sym)

def _kind(sym): return "stock" if sym in ASSETS else "tl" if sym.startswith(timorcoins.PREFIX) else "crypto"

def quote(sym):
    """(price in USD, as-of text) or raises price_unavailable."""
    if not isinstance(sym, str): raise app.Err("unknown_asset")
    if sym.startswith(timorcoins.PREFIX): return timorcoins.quote(sym)  # simulated coin
    refresh([sym])
    if sym not in ASSETS and sym not in _meta: raise app.Err("unknown_asset") if _meta else app.Err("price_unavailable", 503)
    lv = live(sym) if sym not in ASSETS else None
    if lv:
        _cache[sym] = (time.time(), lv["price"], lv["asof"])
        return lv["price"], lv["asof"]
    hit = _cache.get(sym)
    if not hit or time.time() - hit[0] > STALE: raise app.Err("price_unavailable", 503)
    return hit[1], hit[2]

def ticker(c, uid, d):
    sym = d.get("symbol")
    price, asof = quote(sym)
    if sym.startswith(timorcoins.PREFIX):
        s = timorcoins.stats(sym); return {"price": price, "asof": asof, "chg": s["chg"], "hi": s["hi"], "lo": s["lo"], "vol": None, "idr": None}
    m, lv = _meta.get(sym, {}), live(sym) or {}
    idr = None
    try:
        import money
        idr = price * money.rates()[0]["IDR"]
    except Exception: pass
    return {"price": price, "asof": asof, "chg": lv.get("chg", m.get("chg")), "hi": lv.get("hi", m.get("hi")), "lo": lv.get("lo", m.get("lo")),
            "vol": lv.get("vol", m.get("vol")), "idr": idr}

def assets(c, uid, d):
    """Market list. d: kind=crypto|stock, q=search text, sort=cap|chg|vol."""
    kind = d.get("kind", "crypto")
    if kind not in ("crypto", "stock", "tl"): raise app.Err("invalid_kind")
    q = str(d.get("q", "")).strip().lower()[:30]
    if kind == "tl":
        out = [x for x in timorcoins.rows(c) if not q or q in x["symbol"].lower() or q in x["name"].lower()]
        sort = d.get("sort", "cap")
        if sort == "chg": out.sort(key=lambda x: -x["chg"])
        elif sort == "vol": out.sort(key=lambda x: -x["vol"])
        return out
    syms = list(ASSETS) if kind == "stock" else sorted(_meta, key=lambda s: _meta[s]["rank"]) if (refresh_crypto() or True) else []
    if kind == "stock": refresh(syms)
    out = []
    for s in syms:
        if q and q not in s.lower() and q not in _name(s).lower(): continue
        hit = _cache.get(s)
        ok = bool(hit) and time.time() - hit[0] <= STALE
        m = _meta.get(s, {})
        out.append({"symbol": s, "kind": kind, "name": _name(s), "price": hit[1] if ok else None, "asof": hit[2] if ok else "",
                    "chg": m.get("chg"), "vol": m.get("vol"), "mc": m.get("mc"), "hi": m.get("hi"), "lo": m.get("lo"),
                    "spark": m.get("spark", []), "rank": m.get("rank")})
    sort = d.get("sort", "cap")
    if sort == "chg": out.sort(key=lambda x: -(x["chg"] if x["chg"] is not None else -1e9))
    elif sort == "vol": out.sort(key=lambda x: -(x["vol"] or 0))
    return out[:150]

_hist = {}  # (symbol, days) -> (fetched, candles)

def _group(rows, n=60):
    """rows: [[t,o,h,l,c],...] -> at most n candles."""
    if len(rows) <= n: return rows
    size = -(-len(rows) // n)
    out = []
    for i in range(0, len(rows), size):
        g = rows[i:i + size]
        out.append([g[0][0], g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4]])
    return out

def candles(c, uid, d):
    sym, days = d.get("symbol"), d.get("days", 7)
    if days not in (1, 7, 30, 90): raise app.Err("invalid_period")
    if isinstance(sym, str) and sym.startswith(timorcoins.PREFIX): return {"candles": timorcoins.candles(sym, days)}
    if sym not in ASSETS: refresh_crypto()
    if sym not in ASSETS and sym not in _meta: raise app.Err("unknown_asset")
    hit = _hist.get((sym, days))
    if hit and time.time() - hit[0] < 300: return {"candles": hit[1]}
    try:
        if sym in ASSETS:
            url = (os.environ.get("HIST_URL") or "https://stooq.com/q/d/l/?s={s}&i=d").replace("{s}", ASSETS[sym][1])
            with urllib.request.urlopen(url, timeout=8) as r: rows = list(csv.reader(io.StringIO(r.read().decode())))[1:]
            rows = [[x[0], float(x[1]), float(x[2]), float(x[3]), float(x[4])] for x in rows if len(x) >= 5][-max(days, 5):]
        elif _meta[sym].get("pair"):
            iv, lim = {1: ("15m", 96), 7: ("1h", 168), 30: ("4h", 180), 90: ("1d", 90)}[days]
            url = (os.environ.get("KLINE_URL") or "https://data-api.binance.vision/api/v3/klines?symbol={pair}&interval={iv}&limit={lim}") \
                .replace("{pair}", _meta[sym]["pair"]).replace("{iv}", iv).replace("{lim}", str(lim))
            with urllib.request.urlopen(url, timeout=8) as r: rows = [[int(x[0]), *map(float, x[1:5])] for x in json.load(r)]
        else:
            url = (os.environ.get("OHLC_URL") or "https://api.coingecko.com/api/v3/coins/{id}/ohlc?vs_currency=usd&days={days}") \
                .replace("{id}", _meta[sym]["id"]).replace("{days}", str(days))
            with urllib.request.urlopen(url, timeout=8) as r: rows = [[int(x[0]), *map(float, x[1:5])] for x in json.load(r)]
    except Exception:
        return {"candles": []}
    rows = _group(rows)
    _hist[(sym, days)] = (time.time(), rows)
    return {"candles": rows}

def orderbook(c, uid, d):
    """Public order book of the USDT pair on Binance's market-data service (display only, no orders are sent there)."""
    sym = d.get("symbol")
    empty = {"bids": [], "asks": [], "source": "", "bidpct": 50}
    if isinstance(sym, str) and sym.startswith(timorcoins.PREFIX): return timorcoins.book(c, sym)
    if not isinstance(sym, str) or sym in ASSETS or sym not in _meta: return empty
    pair = _meta[sym].get("pair") or sym + "USDT"
    url = (os.environ.get("BOOK_URL") or "https://data-api.binance.vision/api/v3/depth?symbol={pair}&limit=10").replace("{pair}", pair)
    try:
        with urllib.request.urlopen(url, timeout=5) as r: j = json.load(r)
        f = lambda rows: [[float(p), float(q)] for p, q in rows][:7]
        bids, asks = f(j["bids"]), f(j["asks"])
        bv, av = sum(q for _, q in bids), sum(q for _, q in asks)
        return {"bids": bids, "asks": asks, "source": "Binance public data", "bidpct": round(100 * bv / (bv + av), 1) if bv + av else 50}
    except Exception:
        return empty

_flow = {}

def flow(c, uid, d):
    """Real taker buy vs sell money for one coin (last 24 hourly candles from Binance): who is pushing the price."""
    sym = d.get("symbol")
    empty = {"hours": [], "w": {}, "source": ""}
    if not isinstance(sym, str) or sym in ASSETS: return empty
    refresh_crypto()
    m = _meta.get(sym)
    if not m or not m.get("pair"): return empty
    hit = _flow.get(sym)
    if hit and time.time() - hit[0] < 60: return hit[1]
    url = (os.environ.get("FLOW_URL") or "https://data-api.binance.vision/api/v3/klines?symbol={pair}&interval=1h&limit=24").replace("{pair}", m["pair"])
    try:
        with urllib.request.urlopen(url, timeout=6) as r: j = json.load(r)
        hours = [[int(x[0]), float(x[10]), float(x[7]) - float(x[10])] for x in j]  # time, taker-buy money, taker-sell money (USDT)
    except Exception:
        return empty
    if not hours: return empty
    w = {}
    for n in (1, 4, 24):
        part = hours[-n:]
        w[str(n)] = {"buy": sum(x[1] for x in part), "sell": sum(x[2] for x in part)}
    out = {"hours": hours, "w": w, "source": "Binance public data"}
    _flow[sym] = (time.time(), out)
    return out

_fast = {}

def _klines(pair, interval, limit):
    """[(quote money, taker-buy money, trades)] per candle from Binance public klines."""
    url = (os.environ.get("KLINES_URL") or "https://data-api.binance.vision/api/v3/klines?symbol={pair}&interval={iv}&limit={lim}") \
        .replace("{pair}", pair).replace("{iv}", interval).replace("{lim}", str(limit))
    with urllib.request.urlopen(url, timeout=5) as r: rows = json.load(r)
    return [(float(x[7]), float(x[10]), int(x[8])) for x in rows]

def _win(rows):
    q, b = sum(x[0] for x in rows), sum(x[1] for x in rows)
    return {"buy": b, "sell": q - b, "trades": sum(x[2] for x in rows)}

def _pair(sym):
    if not isinstance(sym, str) or sym in ASSETS: return None
    refresh_crypto()
    return (_meta.get(sym) or {}).get("pair")

def flowfast(c, uid, d):
    """Money in (taker buys) and out (taker sells) over the last 1 second, 1, 5, 10 and 15 minutes."""
    pair = _pair(d.get("symbol"))
    if not pair: return {"w": {}}
    hit = _fast.get(pair)
    if hit and time.time() - hit[0] < 2: return hit[1]
    w = {}
    try:
        m = _klines(pair, "1m", 15)
        for n, k in ((1, "1m"), (5, "5m"), (10, "10m"), (15, "15m")): w[k] = _win(m[-n:])
    except Exception: pass
    try: w["1s"] = _win(_klines(pair, "1s", 1))
    except Exception: pass
    out = {"w": w, "source": "Binance public data" if w else ""}
    _fast[pair] = (time.time(), out)
    return out

def flowcustom(c, uid, d):
    """Same numbers for any window the user types (1 minute to 7 days)."""
    minutes = d.get("minutes")
    pair = _pair(d.get("symbol"))
    if type(minutes) is not int or not 1 <= minutes <= 10080: raise app.Err("invalid_period")
    if not pair: return {"minutes": minutes}
    try:
        if minutes <= 1000: rows, approx = _klines(pair, "1m", minutes), False
        else: rows, approx = _klines(pair, "1h", min(168, max(1, round(minutes / 60)))), True  # whole hours for long windows
    except Exception:
        return {"minutes": minutes}
    return {"minutes": minutes, "approx": approx, **_win(rows)}

def _admin(c, uid):
    r = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
    return bool(r) and features.is_admin(r[0])

def volume(c, uid, d):
    """Real volume from the trades table (everyone, anonymous): what is bought and sold most, in USD."""
    days = d.get("days", 7)
    if days not in (1, 7, 30, 0): raise app.Err("invalid_period")
    since = time.time() - days * 86400 if days else 0
    rows = c.execute("SELECT symbol,side,COUNT(*),COALESCE(SUM(cents),0) FROM trades WHERE created>? GROUP BY symbol,side", (since,)).fetchall()
    agg = {}
    for sym, side, n, cents in rows:
        x = agg.setdefault(sym, {"symbol": sym, "name": _name(sym), "kind": _kind(sym), "buy": 0, "sell": 0, "buys": 0, "sells": 0})
        x[side], x[side + "s"] = cents, n
    items = sorted(agg.values(), key=lambda x: -(x["buy"] + x["sell"]))
    for x in items: x["net"] = x["buy"] - x["sell"]
    top = lambda key: max((x for x in items if x[key]), key=lambda x: x[key], default=None)
    tb, ts = top("buy"), top("sell")
    return {"items": items, "top_buy": tb and tb["symbol"], "top_sell": ts and ts["symbol"],
            "total_buy": sum(x["buy"] for x in items), "total_sell": sum(x["sell"] for x in items), "days": days}

def _position(c, uid, sym):
    rows = c.execute("SELECT side,qty FROM trades WHERE user_id=? AND symbol=?", (uid, sym)).fetchall()
    moved = c.execute("SELECT COALESCE(SUM(CASE WHEN to_user=? THEN qty ELSE -qty END),0) FROM ctransfers WHERE symbol=? AND (to_user=? OR from_user=?)", (uid, sym, uid, uid)).fetchone()[0]
    return sum(q if s == "buy" else -q for s, q in rows) + int(moved)  # coins sent to / received from another user's address count too

def _reserved(c, uid, sym):
    """Coins held back by open spot sell orders."""
    return int(c.execute("SELECT COALESCE(SUM(qty),0) FROM sorders WHERE user_id=? AND symbol=? AND side='sell' AND status IN ('open','pending')", (uid, sym)).fetchone()[0] or 0)

def _trade_row(c, uid, sym, side, qty, price, cents):
    def go(tid):
        c.execute("INSERT INTO trades(user_id,symbol,side,qty,price,cents,created) VALUES(?,?,?,?,?,?,?)",
                  (uid, sym, side, qty, price, cents, time.time()))
    return go

def trade(c, uid, d):
    sym = d.get("symbol")
    if isinstance(sym, str) and sym.startswith(timorcoins.PREFIX):
        with timorcoins.locked(): return _trade(c, uid, d)
    return _trade(c, uid, d)

def _trade(c, uid, d):
    sym, side, key = d.get("symbol"), d.get("side"), app.text(d, "key", 8, 64)
    if side not in ("buy", "sell"): raise app.Err("invalid_trade")
    price, _ = quote(sym)
    P, tl, plan = Decimal(str(price)), sym.startswith(timorcoins.PREFIX), None
    if side == "buy":
        cents = d.get("cents")
        if type(cents) is not int or not 0 < cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
        if tl: plan = timorcoins.plan_buy(sym, cents); qty, price = plan["qty"], plan["price"]  # local coin: the price moves with what you buy
        else: qty = int(Decimal(cents) / 100 / P * 10**8)
        if qty < 1: raise app.Err("amount_too_small")
        fs = fx_fees.fee_split(c, uid, cents, "trade_buy", "USD")
        row = _trade_row(c, uid, sym, "buy", qty, price, cents)
        def after(tid):
            row(tid)
            if plan: timorcoins.commit(c, sym, plan["f"])
            if fs["after"]: fs["after"](tid)
        return {"ref": app.post(c, uid, key, f"user:{uid}", "system:market", "USD", cents, f"Buy {sym}",
                                check=lambda: None if _admin(c, uid) else features.check_transfer(c, uid, cents + fs["fee"]), legs=fs["legs"], after=after), "qty": qty}
    qty = d.get("qty")
    if type(qty) is not int or qty < 1: raise app.Err("invalid_amount")
    if _position(c, uid, sym) - _reserved(c, uid, sym) < qty: raise app.Err("insufficient_holdings")
    if tl: plan = timorcoins.plan_sell(sym, qty); proceeds, price = plan["cents"], plan["price"]
    else: proceeds = int(Decimal(qty) / 10**8 * P * 100)
    fs = fx_fees.fee_split(c, uid, proceeds, "trade_sell", "USD", "system:market")
    net = proceeds - fs["fee"]
    if net < 1: raise app.Err("amount_too_small")
    row = _trade_row(c, uid, sym, "sell", qty, price, proceeds)
    def check():
        if features.profile(c, uid)["status"] != "approved" and not _admin(c, uid): raise app.Err("kyc_required", 403)
        if _position(c, uid, sym) - _reserved(c, uid, sym) < qty: raise app.Err("insufficient_holdings")
    def after(tid):
        row(tid)
        if plan: timorcoins.commit(c, sym, plan["f"])
        if fs["after"]: fs["after"](tid)
    return {"ref": app.post(c, uid, key, "system:market", f"user:{uid}", "USD", net, f"Sell {sym}", allow_negative=True,
                            check=check, legs=fs["legs"], after=after), "cents": net}

def portfolio(c, uid, d):
    rows = c.execute("SELECT symbol,side,qty,cents,created FROM trades WHERE user_id=? UNION ALL SELECT symbol,'recv',qty,cents,created FROM ctransfers WHERE to_user=? "
                     "UNION ALL SELECT symbol,'send',qty,cents,created FROM ctransfers WHERE from_user=? ORDER BY 5", (uid, uid, uid)).fetchall()
    pos = {}
    for sym, side, qty, cents, _t in rows:
        q, cost = pos.get(sym, (0, Decimal(0)))
        if side in ("buy", "recv"): q, cost = q + qty, cost + cents
        else:
            cost -= cost * qty / q if q else 0
            q -= qty
        pos[sym] = (q, cost)
    live = [s for s, (q, _) in pos.items() if q > 0]
    refresh([s for s in live if not s.startswith(timorcoins.PREFIX)])
    for s in live:
        if s.startswith(timorcoins.PREFIX): p, a = timorcoins.quote(s); _cache[s] = (time.time(), p, a)
    out, total, total_cost = [], 0, 0
    for sym in live:
        q, cost = pos[sym]
        hit = _cache.get(sym)
        ok = hit and time.time() - hit[0] <= STALE
        value = int(Decimal(q) / 10**8 * Decimal(str(hit[1])) * 100) if ok else None
        out.append({"symbol": sym, "name": _name(sym), "kind": _kind(sym), "qty": q, "cost": int(cost), "price": hit[1] if ok else None,
                    "asof": hit[2] if ok else "", "value": value, "pl": value - int(cost) if value is not None else None})
        if value is not None: total += value; total_cost += int(cost)
    return {"positions": out, "value": total, "cost": total_cost}

ACTIONS = {f.__name__: f for f in (assets, trade, portfolio, volume, candles, orderbook, ticker, flow, flowfast, flowcustom)}
