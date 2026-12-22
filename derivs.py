"""Practice Futures (simulated perpetuals on the live spot price) and Earn (real DeFi stablecoin rate). Test money only."""
import functools, json, os, time, urllib.request
from decimal import Decimal
import app, features, invest, timorcoins
import money as fx_fees

SCHEMA = """
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL,
  symbol TEXT NOT NULL, side TEXT NOT NULL, lev INTEGER NOT NULL, qty INTEGER NOT NULL, entry REAL NOT NULL, margin INTEGER NOT NULL,
  status TEXT NOT NULL, opened REAL NOT NULL, closed REAL NULL, exit_price REAL NULL, pnl INTEGER, UNIQUE(user_id, idem));
CREATE TABLE IF NOT EXISTS ptp(pos_id INTEGER PRIMARY KEY REFERENCES positions(id), tp REAL NULL, sl REAL NULL, reason TEXT NULL);
CREATE TABLE IF NOT EXISTS forders(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
  lev INTEGER NOT NULL, kind TEXT NOT NULL, trigger_price REAL NULL, limit_price REAL NULL, margin INTEGER NOT NULL, tp REAL NULL, sl REAL NULL,
  status TEXT NOT NULL, created REAL NOT NULL, UNIQUE(user_id, idem));
CREATE TABLE IF NOT EXISTS earn(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL, cents INTEGER NOT NULL,
  apy REAL NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL, opened REAL NOT NULL, closed REAL NULL, interest INTEGER, UNIQUE(user_id, idem));
"""
LEVS = (2, 5, 10, 20)
LIQ = Decimal("0.9")  # liquidated when the loss reaches 90% of the margin; the whole margin is then lost
YEAR = 31557600

def _dir(side): return 1 if side == "long" else -1

def liq_price(side, entry, lev):
    return float(Decimal(str(entry)) * (1 - LIQ / lev if side == "long" else 1 + LIQ / lev))

def liq_of(side, entry, qty, margin):
    """Liquidation price of a running position: where the loss reaches 90% of the margin it has now (adding margin moves it away)."""
    dp = float(LIQ * Decimal(margin) / 100 / (Decimal(qty) / 10**8))
    return max(1e-12, entry - dp) if side == "long" else entry + dp

def pnl_of(side, entry, price, qty):
    return int((Decimal(str(price)) - Decimal(str(entry))) * _dir(side) * qty / 10**8 * 100)  # cents, rounded toward zero

def _live(sym):
    """Futures run on coins with a live Binance pair, and on the simulated Crypto Lokal coins."""
    return sym.startswith(timorcoins.PREFIX) or bool((invest._meta.get(sym) or {}).get("pair"))

def _quote(sym):
    """Local coins have their own futures price (longs push it up, shorts down); every other coin uses its spot price."""
    return timorcoins.fquote(sym) if sym.startswith(timorcoins.PREFIX) else invest.quote(sym)

def _range(sym, since):
    """(lowest, highest) traded price since a time, from 1m/1h Binance klines; None if unknown."""
    if isinstance(sym, str) and sym.startswith(timorcoins.PREFIX): return timorcoins.frange_since(sym, since)
    pair = (invest._meta.get(sym) or {}).get("pair")
    if not pair: return None
    mins = (time.time() - since) / 60
    iv, lim = ("1m", int(mins) + 2) if mins <= 900 else ("1h", min(1000, int(mins / 60) + 2))
    url = (os.environ.get("KLINES_URL") or "https://data-api.binance.vision/api/v3/klines?symbol={pair}&interval={iv}&limit={lim}") \
        .replace("{pair}", pair).replace("{iv}", iv).replace("{lim}", str(lim))
    try:
        with urllib.request.urlopen(url, timeout=6) as r: rows = json.load(r)
        rows = [x for x in rows if float(x[6]) >= since * 1000]  # only candles that closed after the position opened
        return min(float(x[3]) for x in rows), max(float(x[2]) for x in rows)
    except Exception:
        return None

def _unfrozen(c, uid):
    if c.execute("SELECT 1 FROM freezes WHERE user_id=?", (uid,)).fetchone(): raise app.Err("account_frozen", 403)

def _check_open(c, uid, cents):
    _unfrozen(c, uid)  # the futures wallet is a separate account, so the ledger's own freeze check does not see it
    if invest._admin(c, uid): return
    features.check_transfer(c, uid, cents)

def _num(d, k):
    v = d.get(k)
    if v is None or v == "": return None
    if type(v) not in (int, float) or not 0 < v < 1e12: raise app.Err("invalid_price")
    return float(v)

def _check_levels(side, ref, lev, tp, sl):
    """Take profit must be on the profit side of the entry, stop loss between entry and liquidation."""
    lp = liq_price(side, ref, lev)
    if side == "long":
        if (tp is not None and tp <= ref) or (sl is not None and not lp < sl < ref): raise app.Err("invalid_tpsl")
    else:
        if (tp is not None and tp >= ref) or (sl is not None and not ref < sl < lp): raise app.Err("invalid_tpsl")

def _set_tpsl(c, pid, tp, sl):
    c.execute("INSERT INTO ptp(pos_id,tp,sl) VALUES(?,?,?) ON CONFLICT(pos_id) DO UPDATE SET tp=excluded.tp, sl=excluded.sl", (pid, tp, sl))

def _args(c, uid, d):
    sym, side, lev = d.get("symbol"), d.get("side"), d.get("lev")
    key, margin = app.text(d, "key", 8, 64), d.get("cents")
    if side not in ("long", "short") or lev not in LEVS or sym in invest.ASSETS: raise app.Err("invalid_trade")
    if type(margin) is not int or not 100 <= margin <= app.MAX_CENTS: raise app.Err("invalid_amount")
    return sym, side, lev, key, margin, _num(d, "tp"), _num(d, "sl")

def _open(c, uid, sym, side, lev, margin, key, tp, sl, price=None, src=None, mkt=False):
    """Open a position now. src = account holding the margin (the user, or a reserved order account)."""
    old = c.execute("SELECT id FROM positions WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    if price is None: price, _ = _quote(sym)
    if not _live(sym): raise app.Err("price_unavailable", 503)  # only coins with a live Binance pair
    notional = margin * lev
    plan = None
    if sym.startswith(timorcoins.PREFIX):  # local coin: the position moves the futures price; a filled order enters at its flat level
        plan = timorcoins.fplan_open(sym, side, notional, None if mkt else price); qty, price = plan["qty"], plan["price"]
    else: qty = int(Decimal(notional) / 100 / Decimal(str(price)) * 10**8)
    if qty < 1: raise app.Err("amount_too_small")
    def after(tid):
        if plan: timorcoins.fcommit(c, sym, plan["g"])
        if fs["after"]: fs["after"](tid)
    fs = fx_fees.fee_split(c, uid, notional, "futures", "USD", f"futw:{uid}")
    pid = c.execute("""INSERT INTO positions(user_id,idem,symbol,side,lev,qty,entry,margin,status,opened) VALUES(?,?,?,?,?,?,?,?,'pending',?) RETURNING id""",
                    (uid, key, sym, side, lev, qty, price, margin, time.time())).fetchone()[0]
    try:
        app.post(c, uid, f"pos-{pid}-open", src or f"futw:{uid}", f"margin:{pid}", "USD", margin, f"Futures open {sym}",
                 check=(lambda: _check_open(c, uid, margin + fs["fee"])) if not src else None, legs=fs["legs"], after=after)
    except BaseException:
        c.execute("DELETE FROM positions WHERE id=?", (pid,)); raise
    c.execute("UPDATE positions SET status='open', opened=? WHERE id=?", (time.time(), pid))  # after the position's own price move, which must not count as its own range
    if tp is not None or sl is not None: _set_tpsl(c, pid, tp, sl)
    return {"id": pid, "entry": price, "qty": qty, "liq": liq_price(side, price, lev)}

def futures_open(c, uid, d):
    sym, side, lev, key, margin, tp, sl = _args(c, uid, d)
    if c.execute("SELECT id FROM positions WHERE user_id=? AND idem=?", (uid, key)).fetchone(): return _open(c, uid, sym, side, lev, margin, key, tp, sl)
    price, _ = _quote(sym)
    _check_levels(side, price, lev, tp, sl)
    return _open(c, uid, sym, side, lev, margin, key, tp, sl, price, mkt=True)

def futures_order(c, uid, d):
    """market (now) | limit (price) | stop (trigger, then market) | stoplimit (trigger, then limit). Margin is reserved until it fills or is cancelled."""
    kind = d.get("kind") or "market"
    if kind == "market": return futures_open(c, uid, d)
    if kind not in ("limit", "stop", "stoplimit"): raise app.Err("invalid_trade")
    sym, side, lev, key, margin, tp, sl = _args(c, uid, d)
    lim, trig = _num(d, "limit"), _num(d, "trigger")
    if kind in ("limit", "stoplimit") and lim is None: raise app.Err("invalid_price")
    if kind in ("stop", "stoplimit"):
        if trig is None: raise app.Err("invalid_price")
        price, _ = _quote(sym)
        if (side == "long" and trig <= price) or (side == "short" and trig >= price): raise app.Err("invalid_trigger")
    else: trig = None
    if kind == "stop": lim = None
    old = c.execute("SELECT id FROM forders WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    if not _live(sym): raise app.Err("price_unavailable", 503)
    _check_levels(side, lim or trig, lev, tp, sl)
    oid = c.execute("""INSERT INTO forders(user_id,idem,symbol,side,lev,kind,trigger_price,limit_price,margin,tp,sl,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?) RETURNING id""",
                    (uid, key, sym, side, lev, kind, trig, lim, margin, tp, sl, time.time())).fetchone()[0]
    try:
        app.post(c, uid, f"ord-{oid}-hold", f"futw:{uid}", f"fo:{oid}", "USD", margin, f"Futures order {sym}", check=lambda: _check_open(c, uid, margin))
    except BaseException:
        c.execute("DELETE FROM forders WHERE id=?", (oid,)); raise
    c.execute("UPDATE forders SET status='open' WHERE id=?", (oid,))
    return {"id": oid}

def _cancel(c, uid, oid, sym, margin):
    def after(tid):
        if not c.execute("UPDATE forders SET status='cancelled' WHERE id=? AND status='open'", (oid,)).rowcount: raise app.Err("not_open", 409)
    return app.post(c, None, f"ord-{oid}-cancel", f"fo:{oid}", f"futw:{uid}", "USD", margin, f"Futures cancel {sym}", after=after)

def futures_cancel(c, uid, d):
    oid = d.get("id")
    if type(oid) is not int: raise app.Err("invalid_id")
    r = c.execute("SELECT symbol,margin,status FROM forders WHERE id=? AND user_id=?", (oid, uid)).fetchone()
    if not r: raise app.Err("not_found", 404)
    if r[2] != "open": raise app.Err("not_open", 409)
    _cancel(c, uid, oid, r[0], r[1])
    return {"ok": True}

def _process_orders(c, uid):
    """Fill pending orders whose price was reached (now, or in the candles since the order was placed)."""
    for oid, sym, side, lev, kind, trig, lim, margin, tp, sl, created in c.execute(
            "SELECT id,symbol,side,lev,kind,trigger_price,limit_price,margin,tp,sl,created FROM forders WHERE user_id=? AND status='open' ORDER BY id", (uid,)).fetchall():
        try: price, _ = _quote(sym)
        except app.Err: continue
        rng = _range(sym, created)
        lo, hi = (min(rng[0], price), max(rng[1], price)) if rng else (price, price)
        up = lambda lv: price if price >= lv else (lv if hi >= lv else None)    # price rises to the level
        down = lambda lv: price if price <= lv else (lv if lo <= lv else None)  # price falls to the level
        if kind in ("stop", "stoplimit"):
            px = up(trig) if side == "long" else down(trig)
            if px is None: continue
            if kind == "stoplimit":  # triggered: from now on it is a plain limit order
                c.execute("UPDATE forders SET kind='limit', trigger_price=NULL, created=? WHERE id=?", (time.time(), oid)); continue
        else:
            px = down(lim) if side == "long" else up(lim)
            if px is None: continue
        try:
            _open(c, uid, sym, side, lev, margin, f"ord-{oid}", tp, sl, px, src=f"fo:{oid}")
            c.execute("UPDATE forders SET status='filled' WHERE id=?", (oid,))
        except app.Err:
            try: _cancel(c, uid, oid, sym, margin)  # e.g. not enough balance left for the fee
            except app.Err: pass

def futures_orders(c, uid, d):
    _process_orders(c, uid)
    return [{"id": r[0], "symbol": r[1], "side": r[2], "lev": r[3], "kind": r[4], "trigger": r[5], "limit": r[6], "margin": r[7], "tp": r[8], "sl": r[9], "created": r[10]}
            for r in c.execute("SELECT id,symbol,side,lev,kind,trigger_price,limit_price,margin,tp,sl,created FROM forders WHERE user_id=? AND status='open' ORDER BY id DESC", (uid,)).fetchall()]

def futures_addmargin(c, uid, d):
    """Isolated margin: put more of the Futures wallet into one position. Its liquidation price moves away; other positions are not touched."""
    pid, cents = d.get("id"), d.get("cents")
    if type(pid) is not int: raise app.Err("invalid_id")
    if type(cents) is not int or not 100 <= cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
    row = c.execute("SELECT status FROM positions WHERE id=? AND user_id=?", (pid, uid)).fetchone()
    if not row: raise app.Err("not_found", 404)
    if row[0] != "open": raise app.Err("not_open", 409)
    _unfrozen(c, uid)
    key = app.text(d, "key", 8, 64)
    def after(tid):
        if not c.execute("UPDATE positions SET margin=margin+? WHERE id=? AND status='open'", (cents, pid)).rowcount: raise app.Err("not_open", 409)
    app.post(c, uid, f"pos-{pid}-addm-{key}", f"futw:{uid}", f"margin:{pid}", "USD", cents, "Futures add margin", after=after)
    r = c.execute(f"SELECT {_COLS} FROM positions WHERE id=?", (pid,)).fetchone()
    return {"margin": r[7], "liq": liq_of(r[3], r[6], r[5], r[7])}

def futures_tpsl(c, uid, d):
    pid = d.get("id")
    if type(pid) is not int: raise app.Err("invalid_id")
    row = c.execute(f"SELECT {_COLS},status FROM positions WHERE id=? AND user_id=?", (pid, uid)).fetchone()
    if not row: raise app.Err("not_found", 404)
    if row[-1] != "open": raise app.Err("not_open", 409)
    tp, sl = _num(d, "tp"), _num(d, "sl")
    price, _ = _quote(row[2])
    _check_levels(row[3], price, row[4], tp, sl)
    _set_tpsl(c, pid, tp, sl)
    return {"ok": True}

def _finish(c, pos, price, liquidated, reason="manual", plan=None):
    pid, uid, sym, side, lev, qty, entry, margin = pos
    pnl = -margin if liquidated else max(-margin, pnl_of(side, entry, price, qty))
    legs = []
    if pnl > 0: legs.append(("system:futures", f"futw:{uid}", "USD", pnl))
    elif pnl < 0: legs.append((f"margin:{pid}", "system:futures", "USD", -pnl))
    pay = margin + pnl if pnl < 0 else margin
    def after(tid):
        if plan: timorcoins.fcommit(c, sym, plan["g"])
        n = c.execute("UPDATE positions SET status=?, closed=?, exit_price=?, pnl=? WHERE id=? AND status='open'",
                      ("liquidated" if liquidated else "closed", time.time(), price, pnl, pid)).rowcount
        if not n: raise app.Err("not_open", 409)
        c.execute("INSERT INTO ptp(pos_id,reason) VALUES(?,?) ON CONFLICT(pos_id) DO UPDATE SET reason=excluded.reason", (pid, "liq" if liquidated else reason))
    if pay > 0:
        return app.post(c, None, f"pos-{pid}-close", f"margin:{pid}", f"futw:{uid}", "USD", pay, f"Futures close {sym}",
                        allow_negative=False, legs=legs, after=after)
    # liquidated: margin goes to the platform side of the book
    return app.post(c, None, f"pos-{pid}-close", f"margin:{pid}", "system:futures", "USD", margin, f"Futures close {sym}", after=after)

_COLS = "id,user_id,symbol,side,lev,qty,entry,margin"

def _eval(c, row):
    """(current price, event, exit price). event is None, 'liq', 'sl' or 'tp': the first one reached since the position opened
    (liquidation is checked before stop loss, stop loss before take profit, because the candles do not say which came first)."""
    pid, uid, sym, side, lev, qty, entry, margin = row
    price, _ = _quote(sym)
    lp = liq_of(side, entry, qty, margin)
    opened = c.execute("SELECT opened FROM positions WHERE id=?", (pid,)).fetchone()[0]
    rng = _range(sym, opened)
    lo, hi = (min(rng[0], price), max(rng[1], price)) if rng else (price, price)
    tp, sl = c.execute("SELECT tp,sl FROM ptp WHERE pos_id=?", (pid,)).fetchone() or (None, None)
    if side == "long":
        if lo <= lp: return price, "liq", price
        if sl and lo <= sl: return price, "sl", min(sl, price)
        if tp and hi >= tp: return price, "tp", max(tp, price)
    else:
        if hi >= lp: return price, "liq", price
        if sl and hi >= sl: return price, "sl", max(sl, price)
        if tp and lo <= tp: return price, "tp", min(tp, price)
    return price, None, price

def _apply(c, row, price, ev, px):
    if row[2].startswith(timorcoins.PREFIX):  # closing pushes the futures price back; an event close happens at its flat level
        try: plan = timorcoins.fplan_close(row[2], row[3], row[5], px if ev else None)
        except app.Err: plan = None  # at the price limit a position must still be closable, just without moving the price
        if plan: return _finish(c, row, plan["price"], ev == "liq", ev or "manual", plan)
    return _finish(c, row, px if ev else price, ev == "liq", ev or "manual")

def futures_close(c, uid, d):
    pid = d.get("id")
    if type(pid) is not int: raise app.Err("invalid_id")
    row = c.execute(f"SELECT {_COLS},status FROM positions WHERE id=? AND user_id=?", (pid, uid)).fetchone()
    if not row: raise app.Err("not_found", 404)
    if row[-1] != "open": raise app.Err("not_open", 409)
    price, ev, px = _eval(c, row[:-1])
    ref = _apply(c, row[:-1], price, ev, px)
    p = c.execute("SELECT pnl,status FROM positions WHERE id=?", (pid,)).fetchone()
    return {"ref": ref, "pnl": p[0], "status": p[1]}

def futures_list(c, uid, d):
    _process_orders(c, uid)
    out = []
    for row in c.execute(f"SELECT {_COLS} FROM positions WHERE user_id=? AND status='open' ORDER BY id DESC", (uid,)).fetchall():
        try: price, ev, px = _eval(c, row)
        except app.Err: out.append(_view(c, row, None, "open")); continue
        if ev:  # liquidation / stop loss / take profit was reached while the user was away
            try: _apply(c, row, price, ev, px); continue
            except app.Err: pass
        out.append(_view(c, row, price, "open"))
    done = c.execute("SELECT id,user_id,symbol,side,lev,qty,entry,margin,status,exit_price,pnl FROM positions WHERE user_id=? AND status IN ('closed','liquidated') ORDER BY id DESC LIMIT 15", (uid,)).fetchall()
    for r in done:
        v = _view(c, r[:8], r[9], r[8]); v["pnl"] = r[10]; out.append(v)
    return out

def _view(c, row, price, status):
    pid, uid, sym, side, lev, qty, entry, margin = row
    pnl = pnl_of(side, entry, price, qty) if price and status == "open" else None
    tp, sl, reason = c.execute("SELECT tp,sl,reason FROM ptp WHERE pos_id=?", (pid,)).fetchone() or (None, None, None)
    return {"id": pid, "symbol": sym, "side": side, "lev": lev, "qty": qty, "entry": entry, "margin": margin, "price": price,
            "size": int(Decimal(qty) / 10**8 * Decimal(str(entry)) * 100), "tp": tp, "sl": sl, "reason": reason,
            "liq": liq_of(side, entry, qty, margin), "pnl": pnl, "status": status, "roe": round(100 * pnl / margin, 2) if pnl is not None else None}

# ---------- Earn: USD flexible savings at the live DeFi stablecoin lending rate ----------
_rate = [0.0, None]
EARN_PROJECTS = ("aave-v3", "compound-v3", "spark")

def earn_apy():
    """(apy %, source text, as-of) from DeFiLlama's public pool list; raises rate_unavailable. Nothing is invented."""
    if _rate[1] and time.time() - _rate[0] < 3600: return _rate[1]
    try:
        url = os.environ.get("EARN_URL") or "https://yields.llama.fi/pools"
        with urllib.request.urlopen(url, timeout=20) as r: j = json.load(r)
        best = None
        for p in j["data"]:
            if p.get("project") in EARN_PROJECTS and p.get("symbol") in ("USDT", "USDC") and (p.get("tvlUsd") or 0) >= 1e8 and (p.get("apy") or 0) > 0:
                if not best or p["apy"] > best["apy"]: best = p
        if not best: raise ValueError
        _rate[:] = [time.time(), (float(best["apy"]), f"{best['project']} · {best['chain']} · {best['symbol']}", time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))]
        return _rate[1]
    except Exception:
        if _rate[1] and time.time() - _rate[0] < 86400: return _rate[1]
        raise app.Err("rate_unavailable", 503)

def _accrued(cents, apy, start, end):
    return int(Decimal(cents) * Decimal(str(apy)) / 100 * Decimal(str(max(0, end - start))) / YEAR)

def earn_list(c, uid, d):
    try: apy, src, asof = earn_apy()
    except app.Err: apy = src = asof = None
    now = time.time()
    rows = c.execute("SELECT id,cents,apy,source,status,opened,closed,interest FROM earn WHERE user_id=? ORDER BY id DESC LIMIT 20", (uid,)).fetchall()
    subs = [{"id": r[0], "cents": r[1], "apy": r[2], "source": r[3], "status": r[4], "opened": r[5],
             "interest": r[7] if r[4] == "redeemed" else _accrued(r[1], r[2], r[5], now)} for r in rows]
    return {"apy": apy, "source": src, "asof": asof, "subs": subs}

def earn_in(c, uid, d):
    cents, key = d.get("cents"), app.text(d, "key", 8, 64)
    if type(cents) is not int or not 100 <= cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
    if features.profile(c, uid)["status"] != "approved" and not invest._admin(c, uid): raise app.Err("kyc_required", 403)
    old = c.execute("SELECT id FROM earn WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    _unfrozen(c, uid)
    apy, src, _ = earn_apy()
    eid = c.execute("INSERT INTO earn(user_id,idem,cents,apy,source,status,opened) VALUES(?,?,?,?,?,'pending',?) RETURNING id", (uid, key, cents, apy, src, time.time())).fetchone()[0]
    try:
        app.post(c, uid, f"earn-{eid}-in", f"earnw:{uid}", f"earn:{eid}", "USD", cents, f"Earn deposit")
    except BaseException:
        c.execute("DELETE FROM earn WHERE id=?", (eid,)); raise
    c.execute("UPDATE earn SET status='active' WHERE id=?", (eid,))
    return {"id": eid, "apy": apy}

def earn_out(c, uid, d):
    eid = d.get("id")
    if type(eid) is not int: raise app.Err("invalid_id")
    r = c.execute("SELECT cents,apy,opened,status FROM earn WHERE id=? AND user_id=?", (eid, uid)).fetchone()
    if not r: raise app.Err("not_found", 404)
    if r[3] != "active": raise app.Err("not_active", 409)
    now = time.time()
    interest = _accrued(r[0], r[1], r[2], now)
    def after(tid):
        if not c.execute("UPDATE earn SET status='redeemed', closed=?, interest=? WHERE id=? AND status='active'", (now, interest, eid)).rowcount:
            raise app.Err("not_active", 409)
    legs = [("system:earn", f"earnw:{uid}", "USD", interest)] if interest > 0 else []
    ref = app.post(c, None, f"earn-{eid}-out", f"earn:{eid}", f"earnw:{uid}", "USD", r[0], "Earn redeem", legs=legs, after=after)
    return {"ref": ref, "interest": interest}

# ---------- funding for the local coins: every 8 hours (00:00, 08:00, 16:00 UTC) longs and shorts pay each other, like Binance ----------
def _balance(c, acct): return int(c.execute("SELECT COALESCE(SUM(cents),0) FROM entries WHERE account=?", (acct,)).fetchone()[0])

def _funding(c):
    """Settle every 8-hour mark that has passed. Runs before any futures action, so nobody can close a position to dodge a payment.
    rate > 0: longs pay shorts, rate < 0: shorts pay longs. The difference between what is paid and received stays in system:funding."""
    now = time.time(); last_t = int(now // timorcoins.FUND_EVERY) * timorcoins.FUND_EVERY
    for sym, k in sorted(timorcoins._load(c).items()):
        r = c.execute("SELECT MAX(t) FROM tfund WHERE symbol=?", (k["symbol"],)).fetchone()[0]
        prev = r if r is not None else int(k["created"] // timorcoins.FUND_EVERY) * timorcoins.FUND_EVERY
        for T in list(range(int(prev) + timorcoins.FUND_EVERY, last_t + 1, timorcoins.FUND_EVERY))[-12:]:
            pf, ps = timorcoins.fbase(k, T), timorcoins._base(k, T)
            rate = timorcoins.funding_rate(pf / ps - 1)
            if not c.execute("INSERT INTO tfund(symbol,t,rate) VALUES(?,?,?) ON CONFLICT(symbol,t) DO NOTHING", (k["symbol"], T, rate)).rowcount: continue
            for pid, uid, side, qty in c.execute("SELECT id,user_id,side,qty FROM positions WHERE symbol=? AND status='open' AND opened<=?", (sym, T)).fetchall():
                amt = int(abs(rate) * qty / 10**8 * pf * 100)
                if not amt: continue
                pays = (rate > 0) == (side == "long")
                try:
                    if pays:
                        amt = min(amt, _balance(c, f"futw:{uid}"))  # a wallet that cannot cover it pays what it has
                        if amt: app.post(c, None, f"fund-{pid}-{T}", f"futw:{uid}", "system:funding", "USD", amt, f"Funding {sym}")
                    else: app.post(c, None, f"fund-{pid}-{T}", "system:funding", f"futw:{uid}", "USD", amt, f"Funding {sym}")
                except app.Err: pass

# ---------- separate wallets: Spot (the main USD wallet) / Futures / Earn ----------
WALLETS = {"spot": "user:{}", "fut": "futw:{}", "earn": "earnw:{}", "mar": "marw:{}"}

def wal_balances(c, uid, d):
    return {k: int(app.balance(c, a.format(uid), "USD")) for k, a in WALLETS.items()}

def wal_move(c, uid, d):
    """Move USD between your own Spot, Futures and Earn wallets. No fee."""
    src, dst, cents, key = d.get("from"), d.get("to"), d.get("cents"), app.text(d, "key", 8, 64)
    if src not in WALLETS or dst not in WALLETS or src == dst: raise app.Err("invalid_wallet")
    if type(cents) is not int or not 1 <= cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
    _unfrozen(c, uid)
    ref = app.post(c, uid, key, WALLETS[src].format(uid), WALLETS[dst].format(uid), "USD", cents, f"Move {src} to {dst}")
    return {"ref": ref, **wal_balances(c, uid, {})}

def futures_info(c, uid, d):
    """Futures price, spot price, premium and funding of a local coin."""
    sym = d.get("symbol")
    if not (isinstance(sym, str) and sym.startswith(timorcoins.PREFIX)): raise app.Err("unknown_asset")
    k = timorcoins._coin(sym); now = time.time(); pf, ps = timorcoins.fquote(sym)[0], timorcoins.quote(sym)[0]
    prem = timorcoins.fbase(k) / timorcoins._base(k) - 1
    last = c.execute("SELECT rate FROM tfund WHERE symbol=? ORDER BY t DESC LIMIT 1", (k["symbol"],)).fetchone()
    return {"price": pf, "spot": ps, "premium": prem, "rate": timorcoins.funding_rate(prem), "last_rate": last[0] if last else None,
            "next": (int(now // timorcoins.FUND_EVERY) + 1) * timorcoins.FUND_EVERY}

def _locked(f):
    """Futures actions run one at a time and settle funding first, because they may move a local-coin price."""
    @functools.wraps(f)
    def w(c, uid, d):
        with timorcoins.locked():
            _funding(c)
            return f(c, uid, d)
    return w

ACTIONS = {f.__name__: (f if f.__name__.startswith("earn") or f in (futures_info, wal_balances, wal_move) else _locked(f)) for f in (futures_open, futures_order, futures_cancel, futures_addmargin, futures_orders, futures_tpsl, futures_close, futures_list, futures_info, earn_list, earn_in, earn_out, wal_balances, wal_move)}
