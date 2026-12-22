"""Spot orders for the Crypto Lokal coins (TL-): limit, stop (stop-loss), stoplimit, tp (take-profit) and oco (take-profit + stop-loss together).
Test money only, on simulated prices. A buy order reserves its money (plus the fee) in account so:{id}; a sell order reserves the coins.
Orders are checked against the simulated price history since they were placed, so a price that touched the level while you were away still fills."""
import time
from decimal import Decimal
import app, features, invest, timorcoins
import money as fx_fees

SCHEMA = """CREATE TABLE IF NOT EXISTS sorders(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL, symbol TEXT NOT NULL,
  side TEXT NOT NULL, kind TEXT NOT NULL, limit_price REAL NULL, trigger_price REAL NULL, tp REAL NULL, sl REAL NULL, cents BIGINT NULL, qty BIGINT NULL,
  hold BIGINT NOT NULL, status TEXT NOT NULL, reason TEXT NULL, fill_price REAL NULL, created REAL NOT NULL, closed REAL NULL);
CREATE UNIQUE INDEX IF NOT EXISTS sorders_idem ON sorders(user_id, idem);
CREATE INDEX IF NOT EXISTS sorders_user ON sorders(user_id, status);"""
KINDS = ("limit", "stop", "stoplimit", "tp", "oco")

def _px(d, k):
    v = d.get(k)
    if v is None: return None
    if type(v) not in (int, float) or isinstance(v, bool) or not 0 < v < 1e9: raise app.Err("invalid_price")
    return float(v)

def spot_order(c, uid, d):
    sym, side, kind, key = d.get("symbol"), d.get("side"), d.get("kind"), app.text(d, "key", 8, 64)
    if not (isinstance(sym, str) and sym.startswith(timorcoins.PREFIX)) or side not in ("buy", "sell") or kind not in KINDS: raise app.Err("invalid_trade")
    if kind in ("tp", "oco") and side != "sell": raise app.Err("invalid_trade")
    old = c.execute("SELECT id FROM sorders WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    price, _ = invest.quote(sym)
    lim, trig, tp, sl = _px(d, "limit"), _px(d, "trigger"), _px(d, "tp"), _px(d, "sl")
    if kind in ("limit", "stoplimit") and lim is None: raise app.Err("invalid_price")
    if kind in ("stop", "stoplimit", "tp") and trig is None: raise app.Err("invalid_price")
    if kind == "oco" and (tp is None or sl is None): raise app.Err("invalid_price")
    if kind in ("stop", "stoplimit") and ((side == "buy" and trig <= price) or (side == "sell" and trig >= price)): raise app.Err("invalid_trigger")
    if kind == "tp" and trig <= price: raise app.Err("invalid_trigger")
    if kind == "oco" and not sl < price < tp: raise app.Err("invalid_trigger")
    if kind not in ("limit", "stoplimit"): lim = None
    if kind not in ("stop", "stoplimit", "tp"): trig = None
    if kind != "oco": tp = sl = None
    cents = qty = None; hold = 0
    if side == "buy":
        cents = d.get("cents")
        if type(cents) is not int or not 0 < cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
        hold = cents + fx_fees.fee_split(c, uid, cents, "trade_buy", "USD")["fee"]
    else:
        qty = d.get("qty")
        if type(qty) is not int or qty < 1: raise app.Err("invalid_amount")
        if features.profile(c, uid)["status"] != "approved" and not invest._admin(c, uid): raise app.Err("kyc_required", 403)
        if invest._position(c, uid, sym) - invest._reserved(c, uid, sym) < qty: raise app.Err("insufficient_holdings")
    oid = c.execute("""INSERT INTO sorders(user_id,idem,symbol,side,kind,limit_price,trigger_price,tp,sl,cents,qty,hold,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'pending',?) RETURNING id""",
                    (uid, key, sym, side, kind, lim, trig, tp, sl, cents, qty, hold, time.time())).fetchone()[0]
    if side == "buy":
        try:
            app.post(c, uid, f"so-{oid}-hold", f"user:{uid}", f"so:{oid}", "USD", hold, f"Spot order {sym}",
                     check=lambda: None if invest._admin(c, uid) else features.check_transfer(c, uid, hold))
        except BaseException:
            c.execute("DELETE FROM sorders WHERE id=?", (oid,)); raise
    c.execute("UPDATE sorders SET status='open' WHERE id=?", (oid,))
    _process(c, uid)  # a level that is already reached fills now
    return {"id": oid}

def _cancel(c, uid, oid, side, hold, reason="cancelled"):
    def after(tid):
        if not c.execute("UPDATE sorders SET status=?, closed=? WHERE id=? AND status='open'", (reason, time.time(), oid)).rowcount: raise app.Err("not_open", 409)
    if side == "buy": return app.post(c, None, f"so-{oid}-cancel", f"so:{oid}", f"user:{uid}", "USD", hold, "Spot order cancel", after=after)
    if not c.execute("UPDATE sorders SET status=?, closed=? WHERE id=? AND status='open'", (reason, time.time(), oid)).rowcount: raise app.Err("not_open", 409)

def spot_cancel(c, uid, d):
    oid = d.get("id")
    if type(oid) is not int: raise app.Err("invalid_id")
    r = c.execute("SELECT side,hold,status FROM sorders WHERE id=? AND user_id=?", (oid, uid)).fetchone()
    if not r: raise app.Err("not_found", 404)
    if r[2] != "open": raise app.Err("not_open", 409)
    _cancel(c, uid, oid, r[0], r[1]); return {"ok": True}

def _event(sym, side, kind, lim, trig, tp, sl, created):
    """What happened to the order since `created`: ("fill", price, reason) | ("arm", time) | None."""
    hit = timorcoins.first_hit
    if kind == "limit":
        h = hit(sym, created, lim, side == "sell"); return h and ("fill", h[1], "limit")
    if kind == "stop":
        h = hit(sym, created, trig, side == "buy"); return h and ("fill", h[1], "stop")
    if kind == "tp":
        h = hit(sym, created, trig, True); return h and ("fill", h[1], "tp")
    if kind == "stoplimit":
        h = hit(sym, created, trig, side == "buy"); return h and ("arm", h[0])
    a, b = hit(sym, created, tp, True), hit(sym, created, sl, False)  # oco: whichever level the price reached first
    if a and (not b or a[0] <= b[0]): return ("fill", a[1], "tp")
    if b: return ("fill", b[1], "sl")
    return None

def _fill(c, oid, uid, sym, side, cents, qty, hold, px, reason):
    def done(tid):
        if not c.execute("UPDATE sorders SET status='filled', fill_price=?, reason=?, closed=? WHERE id=? AND status='open'", (px, reason, time.time(), oid)).rowcount: raise app.Err("not_open", 409)
    if side == "buy":
        plan = timorcoins.plan_buy(sym, cents, px); q = plan["qty"]  # a filled order is real buying: it pushes the price too
        fs = fx_fees.fee_split(c, uid, cents, "trade_buy", "USD", f"so:{oid}")
        row = invest._trade_row(c, uid, sym, "buy", q, px, cents)
        def after(tid):
            row(tid); done(tid); timorcoins.commit(c, sym, plan["f"])
            if fs["after"]: fs["after"](tid)
        app.post(c, None, f"so-{oid}-fill", f"so:{oid}", "system:market", "USD", cents, f"Buy {sym} (order)", legs=fs["legs"], after=after)
        rest = hold - cents - fs["fee"]
        if rest > 0: app.post(c, None, f"so-{oid}-rest", f"so:{oid}", f"user:{uid}", "USD", rest, "Spot order refund")
        return
    plan = timorcoins.plan_sell(sym, qty, px); proceeds = plan["cents"]
    fs = fx_fees.fee_split(c, uid, proceeds, "trade_sell", "USD", "system:market")
    net = proceeds - fs["fee"]
    if net < 1: raise app.Err("amount_too_small")
    row = invest._trade_row(c, uid, sym, "sell", qty, px, proceeds)
    def after(tid):
        row(tid); done(tid); timorcoins.commit(c, sym, plan["f"])
        if fs["after"]: fs["after"](tid)
    app.post(c, None, f"so-{oid}-fill", "system:market", f"user:{uid}", "USD", net, f"Sell {sym} (order)", allow_negative=True,
             check=lambda: None if invest._position(c, uid, sym) >= qty else (_ for _ in ()).throw(app.Err("insufficient_holdings")), legs=fs["legs"], after=after)

def _process(c, uid):
    with timorcoins.locked(): _process_locked(c, uid)

def _process_locked(c, uid):
    for oid, sym, side, kind, lim, trig, tp, sl, cents, qty, hold, created in c.execute(
            "SELECT id,symbol,side,kind,limit_price,trigger_price,tp,sl,cents,qty,hold,created FROM sorders WHERE user_id=? AND status='open' ORDER BY id", (uid,)).fetchall():
        try: invest.quote(sym)
        except app.Err: continue
        ev = _event(sym, side, kind, lim, trig, tp, sl, created)
        if ev and ev[0] == "arm":  # stop-limit triggered: from that moment it is a plain limit order
            c.execute("UPDATE sorders SET kind='limit', trigger_price=NULL, created=? WHERE id=?", (ev[1], oid))
            kind, created = "limit", ev[1]; ev = _event(sym, side, "limit", lim, None, None, None, created)
        if not ev: continue
        try: _fill(c, oid, uid, sym, side, cents, qty, hold, ev[1], ev[2])
        except app.Err:
            timorcoins.reset()  # drop anything the failed fill may have changed in memory
            try: _cancel(c, uid, oid, side, hold, "rejected")  # e.g. the coins are gone, or the amount became too small
            except app.Err: pass

def spot_orders(c, uid, d):
    _process(c, uid)
    sym = d.get("symbol")
    q, a = "SELECT id,symbol,side,kind,limit_price,trigger_price,tp,sl,cents,qty,status,reason,fill_price,created FROM sorders WHERE user_id=?", [uid]
    if isinstance(sym, str): q += " AND symbol=?"; a.append(sym)
    out = lambda r: dict(zip(("id", "symbol", "side", "kind", "limit", "trigger", "tp", "sl", "cents", "qty", "status", "reason", "fill_price", "created"), r))
    rows = c.execute(q + " ORDER BY id DESC LIMIT 40", a).fetchall()
    return {"open": [out(r) for r in rows if r[10] == "open"], "history": [out(r) for r in rows if r[10] != "open"][:15]}

ACTIONS = {f.__name__: f for f in (spot_order, spot_cancel, spot_orders)}
