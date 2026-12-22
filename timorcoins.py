"""Crypto Lokal: ten made-up coins. The price moves ONLY when real users buy or sell (a buy pushes it up, a sell pushes it down, by an amount
that depends on the coin's public liquidity depth). There is no random walk. Bot SIM only adds a tiny overlay of at most +-0.001% that never adds up.
It is a sandbox price, not a real market, and it is traded with test money only. Volume shown is only what users really traded inside the app."""
import bisect, contextlib, hashlib, math, os, re, secrets, threading, time
import app, features

SCHEMA = """CREATE TABLE IF NOT EXISTS tcoins(symbol TEXT PRIMARY KEY, name TEXT NOT NULL, start REAL NOT NULL, drift REAL NOT NULL, vol REAL NOT NULL, seed INTEGER NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tbot(id INTEGER PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tstate(symbol TEXT PRIMARY KEY, depth REAL NOT NULL, f REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tprice(id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, t REAL NOT NULL, price REAL NOT NULL);
CREATE INDEX IF NOT EXISTS tprice_sym ON tprice(symbol, t);
CREATE TABLE IF NOT EXISTS tfut(symbol TEXT PRIMARY KEY, g REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tfund(id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, t REAL NOT NULL, rate REAL NOT NULL, UNIQUE(symbol, t));"""
PREFIX = "TL-"
DEFAULTS = [("TAIS", "Tais Coin", 0.5), ("KAFE", "Kafé Coin", 2.0), ("RMLU", "Ramelau", 10.0), ("LULK", "Lulik", 1.0), ("DILI", "Dili Coin", 5.0),
            ("ATRO", "Atauro", 0.25), ("BLBO", "Balibo", 0.1), ("SUAI", "Suai", 3.0), ("TUAK", "Tuak", 0.75), ("MAUB", "Maubisse", 1.5)]
MAX_BOTS = 400
MAX_COINS, LOG_CAP = 40, 6.0  # the price can never leave 1/400 .. 400 times its start
DEFAULT_DEPTH, DEPTH_RANGE = 5000.0, (100.0, 10_000_000.0)  # USD of net buying that pushes the price up by a factor e (2.718)
FUT_MULT, FCAP = 2.0, 0.5  # the futures market is its own market: depth = FUT_MULT x spot depth; futures may differ from spot by at most e^0.5
JITTER = 1e-5  # Bot SIM overlay: at most +-0.001% around the real price, never cumulative
_lock, _state = threading.RLock(), {"at": 0.0, "coins": {}}
TLOCK = threading.RLock()  # every action that moves a local-coin price runs under this lock

def reset():
    with _lock: _state.update(at=0.0, coins={})

@contextlib.contextmanager
def locked():
    """Serialise trades on local coins. When it ends the cache is dropped, so the next read sees exactly what the database holds."""
    with TLOCK:
        try: yield
        finally: reset()

def _load(c=None):
    with _lock:
        if time.time() - _state["at"] < 15 and _state["coins"]: return _state["coins"]
        own = c is None
        c = c or app.connect()
        try:
            if not c.execute("SELECT 1 FROM tcoins LIMIT 1").fetchone():
                now = time.time()
                for sym, name, start in DEFAULTS:
                    c.execute("INSERT INTO tcoins(symbol,name,start,drift,vol,seed,created) VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol) DO NOTHING", (sym, name, start, 0.0, 6.0, secrets.randbelow(2**31), now))
            rows = c.execute("SELECT symbol,name,start,drift,vol,seed,created FROM tcoins ORDER BY symbol").fetchall()
            st = {r[0]: (float(r[1]), float(r[2])) for r in c.execute("SELECT symbol,depth,f FROM tstate").fetchall()}
            gs = {r[0]: float(r[1]) for r in c.execute("SELECT symbol,g FROM tfut").fetchall()}
            ev = {}
            for sym, t, p in c.execute("SELECT symbol,t,price FROM tprice ORDER BY symbol,t,id").fetchall(): ev.setdefault(sym, []).append((t, p))
        finally:
            if own: c.close()
        coins = {}
        for r in rows:
            k = dict(zip(("symbol", "name", "start", "drift", "vol", "seed", "created"), r))
            k["depth"], k["f"] = st.get(k["symbol"], (DEFAULT_DEPTH, 0.0))
            k["ev"] = ev.get(k["symbol"], []); k["evt"] = [e[0] for e in k["ev"]]
            k["g"] = gs.get(k["symbol"], 0.0); k["fev"] = ev.get("F:" + k["symbol"], []); k["fevt"] = [e[0] for e in k["fev"]]
            coins[PREFIX + k["symbol"]] = k
        _state.update(at=time.time(), coins=coins)
        return coins

def _coin(sym):
    k = _load().get(sym)
    if not k: raise app.Err("unknown_asset")
    return k

def name(sym):
    k = _load().get(sym); return k["name"] if k else sym

def _base(k, t=None):
    """The price caused by real trades alone, at time t."""
    if t is None: return k["start"] * math.exp(k["f"] / k["depth"])
    i = bisect.bisect_right(k["evt"], t)
    return k["ev"][i - 1][1] if i else k["start"]

def _jit(k, t):
    h = hashlib.sha256(f"{k['seed']}:j:{int(t)}".encode()).digest()
    return 1 + JITTER * (2 * int.from_bytes(h[:8], "big") / 2**64 - 1)

def _price(k, t=None):
    """Shown price: the real-trade price at time t with the Bot SIM overlay (|overlay| <= 0.001%)."""
    t = time.time() if t is None else t
    return max(1e-8, _base(k, t) * _jit(k, t))

def quote(sym, now=None):
    return _price(_coin(sym), now), "SIM"

def stats(sym):
    k, now = _coin(sym), time.time()
    rows = series(sym, 1440)
    hi, lo = max((r[2] for r in rows), default=None), min((r[3] for r in rows), default=None)
    ref = _base(k, max(k["created"], now - 86400)); p = _price(k, now)
    return {"price": p, "asof": "SIM", "chg": round(100 * (p / ref - 1), 2), "hi": hi, "lo": lo}

def series(sym, minutes):
    """[[time ms, open, high, low, close], ...] one row per minute since the coin was created (at most `minutes` rows). Built from the real trades."""
    k, now = _coin(sym), time.time()
    n = int(max(0.0, now - k["created"]) // 60)
    ev, evt, out = k["ev"], k["evt"], []
    for i in range(max(0, n - minutes + 1), n + 1):
        t0, t1 = k["created"] + 60 * i, k["created"] + 60 * (i + 1)
        o = _base(k, t0); cl = _price(k, now) if i == n else _base(k, t1)
        lo_i, hi_i = bisect.bisect_right(evt, t0), bisect.bisect_right(evt, t1 if i < n else now)
        ps = [e[1] for e in ev[lo_i:hi_i]] + [o, cl]
        out.append([int(t0 * 1000), o, max(ps), min(ps), cl])
    return out

def range_since(sym, since):
    """(lowest, highest) real-trade price since `since` (the price at that moment counts). Never None."""
    k, now = _coin(sym), time.time()
    i = bisect.bisect_right(k["evt"], since)
    ps = [_base(k, since)] + [e[1] for e in k["ev"][i:]] + [_base(k)]
    return min(ps), max(ps)

def first_hit(sym, since, level, up):
    """First moment (time, price) after `since` when the real-trade price reached `level` (up: price >= level, else price <= level), or None.
    A level already crossed right now fills at the current price (a gap is never better than the market)."""
    k, now = _coin(sym), time.time()
    i = bisect.bisect_right(k["evt"], since)
    for t, p in k["ev"][i:]:
        if (p >= level if up else p <= level): return t, level
    p = _base(k)
    return (now, p) if (p >= level if up else p <= level) else None

def candles(sym, days):
    import invest
    return invest._group(series(sym, {1: 1440, 7: 10080, 30: 43200, 90: 129600}[days]))

# ---- price impact: price = start * exp(F / depth), F = net USD that real users bought minus sold
def plan_buy(sym, cents, px=None):
    """What buying `cents` of the coin does. Market: the order walks up the curve (the more you buy, the higher the average price).
    px given (a limit order that filled): flat price px. Returns {"qty" (1e-8 units), "price" (average), "f" (the new flow)}; nothing is changed yet."""
    k = _coin(sym); L, f0, N = k["depth"], k["f"], cents / 100
    p0 = k["start"] * math.exp(f0 / L)
    q = (L / p0) * (1 - math.exp(-N / L)) if px is None else N / px
    f1 = f0 + N
    if abs(f1 / L) > LOG_CAP: raise app.Err("price_limit")
    qty = int(q * 1e8)
    if qty < 1: raise app.Err("amount_too_small")
    return {"qty": qty, "price": N / q, "f": f1}

def plan_sell(sym, qty, px=None):
    """What selling `qty` (1e-8 units) does. Returns {"cents", "price" (average), "f"}; the more you sell the lower the average price."""
    k = _coin(sym); L, f0, q = k["depth"], k["f"], qty / 1e8
    p0 = k["start"] * math.exp(f0 / L)
    m = L * math.log1p(q * p0 / L) if px is None else q * px
    f1 = f0 - m
    if abs(f1 / L) > LOG_CAP: raise app.Err("price_limit")
    cents = int(m * 100)
    if cents < 1: raise app.Err("amount_too_small")
    return {"cents": cents, "price": m / q, "f": f1}

def commit(c, sym, f1):
    """Record the new flow and a price point. Call it inside the same ledger transaction as the trade, under locked()."""
    k = _coin(sym); t = max(time.time(), k["ev"][-1][0] + 1e-6 if k["ev"] else 0.0)
    p = k["start"] * math.exp(f1 / k["depth"])
    c.execute("INSERT INTO tstate(symbol,depth,f) VALUES(?,?,?) ON CONFLICT(symbol) DO UPDATE SET f=excluded.f", (k["symbol"], k["depth"], f1))
    c.execute("INSERT INTO tprice(symbol,t,price) VALUES(?,?,?)", (k["symbol"], t, p))
    k["f"] = f1; k["ev"].append((t, p)); k["evt"].append(t)
    _fpoint(c, k, t)  # spot moved, so the futures price moved with it

def _fpoint(c, k, t):
    p = k["start"] * math.exp(k["f"] / k["depth"]) * math.exp(k["g"] / (k["depth"] * FUT_MULT))
    t = max(t, k["fev"][-1][0] + 1e-6 if k["fev"] else 0.0)
    c.execute("INSERT INTO tprice(symbol,t,price) VALUES(?,?,?)", ("F:" + k["symbol"], t, p))
    k["fev"].append((t, p)); k["fevt"].append(t)

# ---- futures market: its own price, pushed by longs (up) and shorts (down), pulled back towards spot by the funding rate
def _fL(k): return k["depth"] * FUT_MULT

def fbase(k, t=None):
    if t is None: return _base(k) * math.exp(k["g"] / _fL(k))
    i = bisect.bisect_right(k["fevt"], t)
    return k["fev"][i - 1][1] if i else _base(k, t)

def fquote(sym, now=None):
    k, t = _coin(sym), now or time.time()
    return max(1e-8, fbase(k) * _jit(k, t)), "SIM"

def frange_since(sym, since):
    k = _coin(sym); i = bisect.bisect_right(k["fevt"], since)
    ps = [fbase(k, since)] + [e[1] for e in k["fev"][i:]] + [fbase(k)]
    return min(ps), max(ps)

def _fcurve(k, buy, q, px=None):
    """Move along the futures curve by q coins. Returns (money moved in USD, new g). buy: price goes up, sell: down."""
    L, g0 = _fL(k), k["g"]; p0 = fbase(k)
    if px is not None: m = q * px
    elif buy:
        x = q * p0 / L
        if x >= 1: raise app.Err("price_limit")
        m = -L * math.log1p(-x)
    else: m = L * math.log1p(q * p0 / L)
    g1 = g0 + m if buy else g0 - m
    if abs(g1 / L) > FCAP: raise app.Err("price_limit")
    return m, g1

def fplan_open(sym, side, notional_cents, px=None):
    """Opening a long buys along the futures curve, opening a short sells along it. px given: a filled limit/stop order at that flat price."""
    k = _coin(sym); p0 = px or fbase(k); q = notional_cents / 100 / p0; qty = int(q * 1e8)
    if qty < 1: raise app.Err("amount_too_small")
    m, g1 = _fcurve(k, side == "long", qty / 1e8, px)
    return {"qty": qty, "price": m / (qty / 1e8), "g": g1}

def fplan_close(sym, side, qty, px=None):
    """Closing a long sells, closing a short buys back."""
    k = _coin(sym); m, g1 = _fcurve(k, side == "short", qty / 1e8, px)
    return {"price": m / (qty / 1e8), "g": g1}

def fcommit(c, sym, g1):
    k = _coin(sym)
    c.execute("INSERT INTO tfut(symbol,g) VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET g=excluded.g", (k["symbol"], g1))
    k["g"] = g1; _fpoint(c, k, time.time())

FUND_EVERY, FUND_INTEREST, FUND_BAND = 28800, 0.0001, 0.0005  # every 8 hours; like Binance: rate = 0.01% + clamp(premium - 0.01%, +-0.05%)

def funding_rate(premium):
    return FUND_INTEREST + max(-FUND_BAND, min(FUND_BAND, premium - FUND_INTEREST))

def rows(c):
    """Market-list rows (kind tl). Volume = money users really traded here in 24h."""
    coins, now = _load(c), time.time()
    vols = {}
    for sym, cents in c.execute("SELECT symbol,SUM(cents) FROM trades WHERE created>? GROUP BY symbol", (now - 86400,)).fetchall():
        if sym.startswith(PREFIX): vols[sym] = int(cents) / 100
    out = []
    for i, (sym, k) in enumerate(sorted(coins.items())):
        s = stats(sym); ser = series(sym, 10080)
        out.append({"symbol": sym, "kind": "tl", "name": k["name"], "price": s["price"], "asof": "SIM", "chg": s["chg"], "vol": vols.get(sym, 0), "mc": None,
                    "bvol": bot_vol(sym, _bots(c)), "hi": s["hi"], "lo": s["lo"], "spark": [r[4] for r in ser[::max(1, len(ser) // 24)]][-24:], "rank": i + 1,
                    "sim": {"depth": k["depth"], "jitter": JITTER * 100}})
    return out

# ---- Bot SIM: clearly labelled simulated activity. Bots are NOT users, hold no money, never touch the ledger and never move the price.
def _bots(c):
    r = c.execute("SELECT n FROM tbot WHERE id=1").fetchone(); return r[0] if r else 0

def _u(seed, tag, h):
    return int.from_bytes(hashlib.sha256(f"{seed}:{tag}:{h}".encode()).digest()[:8], "big") / 2**64

def bot_vol(sym, n, now=None):
    """Simulated Bot SIM volume (USD) in the last 24h. Deterministic per coin and hour; the current hour counts only the part already passed."""
    if n <= 0: return 0.0
    k, now = _coin(sym), now or time.time()
    h0, tot = int(now // 3600), 0.0
    for h in range(h0 - 23, h0 + 1):
        cnt = n * 0.05 * (0.5 + _u(k["seed"], "n", h)); size = 5 + 35 * _u(k["seed"], "s", h)
        tot += cnt * size * (((now % 3600) / 3600) if h == h0 else 1)
    return round(tot, 2)

def bot_feed(n, now=None, limit=12):
    """Recent simulated bot trades; each one carries the label BOT SIM."""
    if n <= 0: return []
    coins, now = sorted(_load().items()), now or time.time()
    out, m0 = [], int(now // 60)
    for j in range(limit):
        m = m0 - j; sym, k = coins[int(_u(0, "c", m) * len(coins)) % len(coins)]
        out.append({"bot": f"Bot SIM #{1 + int(_u(0, 'b', m) * n) % n}", "symbol": sym, "side": "buy" if _u(0, "d", m) < 0.5 else "sell",
                    "usd": round(1 + 49 * _u(0, "a", m), 2), "price": _price(k, m * 60 + 30), "t": m * 60 + 30})
    return out

BOOK_LEVELS = 8

def book(c, sym):
    """Order book of a local coin. The bot levels are SIMULATED (Bot SIM, they change every second, deterministic, never people and never filled);
    open limit orders of real users are added and marked as real. Nothing here moves a price."""
    k, n, now = _coin(sym), _bots(c), time.time()
    sec, p = int(now), _price(_coin(sym), now)
    step = 0.0005
    def bots(sign, tag):
        out = []
        for i in range(1, BOOK_LEVELS + 1):
            cnt = int(n / (BOOK_LEVELS * 2) * (0.3 + 1.4 * _u(k["seed"], f"c{tag}{i}", sec))) if n else 0
            if not cnt: continue
            px = p * (1 + sign * i * step); usd = cnt * (5 + 30 * _u(k["seed"], f"q{tag}{i}", sec))
            out.append([px, usd / px, cnt, 0.0])
        return out
    bids, asks = bots(-1, "b"), bots(1, "a")
    rb, ra = [], []
    for side, price, cents, qty in c.execute("SELECT side,limit_price,cents,qty FROM sorders WHERE symbol=? AND kind='limit' AND status='open'", (sym,)).fetchall():
        q = cents / 100 / price if side == "buy" else qty / 1e8
        (rb if side == "buy" else ra).append([price, q, 0, q])
    rb.sort(key=lambda r: -r[0]); ra.sort(key=lambda r: r[0])
    bids, asks = sorted(bids + rb[:BOOK_LEVELS], key=lambda r: -r[0]), sorted(asks + ra[:BOOK_LEVELS], key=lambda r: r[0])  # real orders are never cut off
    bv, av = sum(r[1] for r in bids), sum(r[1] for r in asks)
    return {"bids": bids, "asks": asks, "sim": True, "bots": n, "source": "SIM", "bidpct": round(100 * bv / (bv + av), 1) if bv + av else 50}

def _admin(c, uid):
    r = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
    if not r or not features.is_admin(r[0]): raise app.Err("forbidden", 403)

def tc_list(c, uid, d):
    return [{"symbol": s[len(PREFIX):], "name": k["name"], "start": k["start"], "depth": k["depth"], "price": _price(k, time.time())} for s, k in sorted(_load(c).items())]

def tb_stats(c, uid, d):
    """Open to every user: real traders and bots are counted apart, so nobody is misled."""
    n, now = _bots(c), time.time()
    ever = c.execute("SELECT COUNT(DISTINCT user_id) FROM trades WHERE substr(symbol,1,3)=?", (PREFIX,)).fetchone()[0]
    day = c.execute("SELECT COUNT(DISTINCT user_id), COALESCE(SUM(cents),0) FROM trades WHERE substr(symbol,1,3)=? AND created>?", (PREFIX, now - 86400)).fetchone()
    coins = _load(c)
    return {"real_traders": ever, "real_traders_24h": day[0], "real_vol_24h": day[1] / 100, "bots": n,
            "bot_vol_24h": round(sum(bot_vol(s, n, now) for s in coins), 2), "feed": bot_feed(n, now),
            "note": "Bot SIM = automatic simulated activity. Bots are not people, hold no money and do not move prices."}

def tb_set(c, uid, d):
    _admin(c, uid)
    n = d.get("bots")
    if type(n) is not int or not 0 <= n <= MAX_BOTS: raise app.Err("invalid_bots")
    c.execute("INSERT INTO tbot(id,n) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET n=excluded.n", (n,))
    features.log(c, uid, "tbot_set", f"bots={n}")

def _num(v, lo, hi):
    if type(v) not in (int, float) or isinstance(v, bool) or not lo <= v <= hi: raise app.Err("invalid_coin")
    return float(v)

def tc_set(c, uid, d):
    """Admin: name the coins, set the start price and the liquidity depth (USD of net buying that multiplies the price by e). Changing the start price
    restarts that coin's history; changing the depth keeps today's price and only changes how strongly future trades push it."""
    with locked():
        _admin(c, uid)
        items = d.get("coins")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_COINS: raise app.Err("invalid_coin")
        _load(c)
        keep = {it.get("symbol") for it in items if isinstance(it, dict)}
        for (sym,) in c.execute("SELECT symbol FROM tcoins").fetchall():
            if sym in keep: continue
            held = sum(q if s == "buy" else -q for s, q in c.execute("SELECT side,qty FROM trades WHERE symbol=?", (PREFIX + sym,)).fetchall())
            if held: raise app.Err("coin_in_use", 409)  # somebody still owns it: it cannot disappear
            for t in ("tcoins", "tstate", "tprice", "tfut", "tfund"): c.execute(f"DELETE FROM {t} WHERE symbol=?", (sym,))
            c.execute("DELETE FROM tprice WHERE symbol=?", ("F:" + sym,))
        for it in items:
            sym = it.get("symbol") if isinstance(it, dict) else None
            if not isinstance(sym, str) or not re.fullmatch(r"[A-Z]{3,6}", sym): raise app.Err("invalid_coin")
            nm = app.text(it, "name", 2, 30)
            start = _num(it.get("start"), 0.0001, 100000)
            depth = _num(it.get("depth", DEFAULT_DEPTH), *DEPTH_RANGE)
            old = _state["coins"].get(PREFIX + sym)
            if old and abs(old["start"] - start) < 1e-12:
                c.execute("UPDATE tcoins SET name=? WHERE symbol=?", (nm, sym))
                if abs(old["depth"] - depth) > 1e-9:  # same price now, different strength: F is rescaled so the price does not jump
                    c.execute("INSERT INTO tstate(symbol,depth,f) VALUES(?,?,?) ON CONFLICT(symbol) DO UPDATE SET depth=excluded.depth, f=excluded.f", (sym, depth, old["f"] * depth / old["depth"]))
                    c.execute("UPDATE tfut SET g=g*? WHERE symbol=?", (depth / old["depth"], sym))
                    features.log(c, uid, "tcoin_set", f"{sym} depth={depth}")
            else:
                c.execute("INSERT INTO tcoins(symbol,name,start,drift,vol,seed,created) VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, start=excluded.start, seed=excluded.seed, created=excluded.created",
                          (sym, nm, start, 0.0, 6.0, secrets.randbelow(2**31), time.time()))
                c.execute("DELETE FROM tprice WHERE symbol=? OR symbol=?", (sym, "F:" + sym)); c.execute("DELETE FROM tfut WHERE symbol=?", (sym,))
                c.execute("INSERT INTO tstate(symbol,depth,f) VALUES(?,?,0) ON CONFLICT(symbol) DO UPDATE SET depth=excluded.depth, f=0", (sym, depth))
                features.log(c, uid, "tcoin_set", f"{sym} start={start} depth={depth}")
        if c.execute("SELECT COUNT(*) FROM tcoins").fetchone()[0] > MAX_COINS: raise app.Err("invalid_coin")

def _current(c):
    return [{"symbol": s[len(PREFIX):], "name": k["name"], "start": k["start"], "depth": k["depth"]} for s, k in sorted(_load(c).items())]

def tc_create(c, uid, d):
    """Admin: add ONE new local coin without touching the others (symbol 3-6 letters, name, start price in USD, optional depth)."""
    with locked():
        _admin(c, uid)
        sym = d.get("symbol"); sym = sym.strip().upper() if isinstance(sym, str) else None
        if not sym or not re.fullmatch(r"[A-Z]{3,6}", sym): raise app.Err("invalid_coin")
        cur = _current(c)
        if any(k["symbol"] == sym for k in cur): raise app.Err("coin_exists", 409)
        tc_set(c, uid, {"coins": cur + [{"symbol": sym, "name": d.get("name"), "start": d.get("start"), "depth": d.get("depth", DEFAULT_DEPTH)}]})
        return {"symbol": sym}

def tc_delete(c, uid, d):
    """Admin: remove a local coin nobody holds (a coin somebody owns cannot disappear)."""
    with locked():
        _admin(c, uid)
        sym = str(d.get("symbol", "")).strip().upper()
        cur = _current(c)
        if not any(k["symbol"] == sym for k in cur): raise app.Err("invalid_coin")
        tc_set(c, uid, {"coins": [k for k in cur if k["symbol"] != sym]})
        features.log(c, uid, "tcoin_deleted", sym)

ACTIONS = {f.__name__: f for f in (tc_create, tc_delete, tc_list, tc_set, tb_stats, tb_set)}
