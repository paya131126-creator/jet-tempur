"""Grid bot (Spot and Futures), Spot Margin and the total-assets page. Test money only.
A grid bot is the user's own automatic strategy: it buys low and sells high between two prices the user chose. It is simulated inside an escrow account
(no orders appear in any order book and it never moves a price); the platform side of its profit and loss is the account system:grid, like system:futures."""
import time
from decimal import Decimal
import app, features, invest, timorcoins, derivs
import money as fx_fees

SCHEMA = """
CREATE TABLE IF NOT EXISTS grids(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL, mode TEXT NOT NULL, side TEXT NOT NULL,
  symbol TEXT NOT NULL, lower REAL NOT NULL, upper REAL NOT NULL, n INTEGER NOT NULL, lev INTEGER NOT NULL, inv INTEGER NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
  last_t REAL NOT NULL, last_p REAL NOT NULL, realized REAL NOT NULL, volume REAL NOT NULL, fills INTEGER NOT NULL, closed REAL NULL, payout INTEGER NULL, UNIQUE(user_id, idem));
CREATE TABLE IF NOT EXISTS gcells(grid_id INTEGER NOT NULL, i INTEGER NOT NULL, open INTEGER NOT NULL, entry REAL NOT NULL, qty REAL NOT NULL, PRIMARY KEY(grid_id, i));
CREATE TABLE IF NOT EXISTS mpos(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), idem TEXT NOT NULL, symbol TEXT NOT NULL, lev INTEGER NOT NULL,
  qty INTEGER NOT NULL, entry REAL NOT NULL, margin INTEGER NOT NULL, borrowed INTEGER NOT NULL, status TEXT NOT NULL, opened REAL NOT NULL, closed REAL NULL,
  exit_price REAL NULL, pnl INTEGER NULL, interest INTEGER NULL, UNIQUE(user_id, idem));
"""
MAX_GRIDS, MAX_N, MIN_INV = 5, 50, 1000
MG_LEVS, MG_DAY_RATE = (2, 3, 5), 0.0003  # interest on the borrowed part: 0.03% per day
FEE = 0.0011
WALLET = {"spot": "user:{}", "fut": "futw:{}"}

def _ok_symbol(sym):
    return isinstance(sym, str) and sym not in invest.ASSETS and derivs._live(sym)

def _cur(mode, sym):
    """The price the bot follows: the real-trade price for local coins (spot or futures curve), the live quote for the others."""
    if sym.startswith(timorcoins.PREFIX):
        k = timorcoins._coin(sym); return timorcoins.fbase(k) if mode == "fut" else timorcoins._base(k)
    return invest.quote(sym)[0]

def _path(mode, sym, since):
    if not sym.startswith(timorcoins.PREFIX): return []
    k = timorcoins._coin(sym)
    return [p for t, p in (k["fev"] if mode == "fut" else k["ev"])[-5000:] if t > since]

def _lv(g, i):
    step = (g["upper"] - g["lower"]) / g["n"]; a = g["lower"] + i * step
    return a, a + step

def _cell_usd(g): return g["inv"] / 100 * g["lev"] / g["n"]

def _step(g, cells, p0, p1):
    """Move the price from p0 to p1 and fill every grid line that was crossed, in the order the price met them."""
    if p1 == p0: return
    up, trig = p1 > p0, []
    for i in range(g["n"]):
        a, b = _lv(g, i); o = cells[i]["open"]
        if g["side"] == "long":
            if o and up and p0 < b <= p1: trig.append((b, i))
            if not o and not up and p1 <= a < p0: trig.append((a, i))
        else:
            if not o and up and p0 < b <= p1: trig.append((b, i))
            if o and not up and p1 <= a < p0: trig.append((a, i))
    trig.sort(reverse=not up)
    for lvl, i in trig:
        c, usd = cells[i], _cell_usd(g)
        if c["open"]:
            g["realized"] += c["qty"] * ((lvl - c["entry"]) if g["side"] == "long" else (c["entry"] - lvl)); c["open"] = 0
        else: c.update(open=1, entry=lvl, qty=usd / lvl)
        g["volume"] += usd; g["fills"] += 1

def _equity(g, cells, p, admin=False):
    """USD value of the bot at price p (fees at 0.11% of what it traded, unless the owner is the admin)."""
    un = sum(c["qty"] * ((p - c["entry"]) if g["side"] == "long" else (c["entry"] - p)) for c in cells.values() if c["open"])
    return g["inv"] / 100 + g["realized"] + un - (0 if admin else FEE * g["volume"])

def _cells(c, gid): return {r[0]: {"open": r[1], "entry": r[2], "qty": r[3]} for r in c.execute("SELECT i,open,entry,qty FROM gcells WHERE grid_id=?", (gid,)).fetchall()}
_GC = "id,user_id,idem,mode,side,symbol,lower,upper,n,lev,inv,status,created,last_t,last_p,realized,volume,fills,closed,payout"
def _grid(c, gid, uid=None):
    r = c.execute(f"SELECT {_GC} FROM grids WHERE id=?" + (" AND user_id=?" if uid else ""), (gid, uid) if uid else (gid,)).fetchone()
    return dict(zip(_GC.split(","), r)) if r else None

def _admin(c, uid): return invest._admin(c, uid)

def _evaluate(c, g):
    """Bring a running bot up to date with the price path since the last look. Futures bots are liquidated at 90% loss of their margin."""
    cells, p0, now = _cells(c, g["id"]), g["last_p"], time.time()
    adm = _admin(c, g["user_id"]); liq = False
    pts = _path(g["mode"], g["symbol"], g["last_t"]) + [_cur(g["mode"], g["symbol"])]
    for p in pts:
        _step(g, cells, p0, p); p0 = p
        if g["mode"] == "fut" and _equity(g, cells, p, adm) <= 0.1 * g["inv"] / 100: liq = True; break
    for i, cl in cells.items():
        c.execute("UPDATE gcells SET open=?, entry=?, qty=? WHERE grid_id=? AND i=?", (cl["open"], cl["entry"], cl["qty"], g["id"], i))
    c.execute("UPDATE grids SET last_t=?, last_p=?, realized=?, volume=?, fills=? WHERE id=?", (now, p0, g["realized"], g["volume"], g["fills"], g["id"]))
    g["last_t"], g["last_p"] = now, p0
    return cells, p0, liq

def grid_create(c, uid, d):
    mode, side, sym, key = d.get("mode"), d.get("side") or "long", d.get("symbol"), app.text(d, "key", 8, 64)
    lo, up, n, lev, inv = d.get("lower"), d.get("upper"), d.get("n"), d.get("lev") or 1, d.get("cents")
    if mode not in WALLET or side not in ("long", "short") or not _ok_symbol(sym): raise app.Err("invalid_trade")
    if mode == "spot" and (side != "long" or lev != 1): raise app.Err("invalid_trade")
    if mode == "fut" and lev not in derivs.LEVS: raise app.Err("invalid_trade")
    if any(type(v) not in (int, float) for v in (lo, up)) or not 0 < lo < up < 1e12: raise app.Err("invalid_price")
    if type(n) is not int or not 2 <= n <= MAX_N: raise app.Err("invalid_grid")
    if type(inv) is not int or not MIN_INV <= inv <= app.MAX_CENTS or inv * lev < n * 100: raise app.Err("invalid_amount")
    old = c.execute("SELECT id FROM grids WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    if c.execute("SELECT COUNT(*) FROM grids WHERE user_id=? AND status='active'", (uid,)).fetchone()[0] >= MAX_GRIDS: raise app.Err("too_many_grids", 409)
    p = _cur(mode, sym)
    if not lo < p < up: raise app.Err("price_out_of_range")
    gid = c.execute("""INSERT INTO grids(user_id,idem,mode,side,symbol,lower,upper,n,lev,inv,status,created,last_t,last_p,realized,volume,fills) VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?,?,?,0,0,0) RETURNING id""",
                    (uid, key, mode, side, sym, float(lo), float(up), n, lev, inv, time.time(), time.time(), p)).fetchone()[0]
    g = _grid(c, gid)
    try:
        app.post(c, uid, f"grid-{gid}-in", WALLET[mode].format(uid), f"grid:{gid}", "USD", inv, f"Grid bot {sym}", check=lambda: derivs._check_open(c, uid, inv))
    except BaseException:
        c.execute("DELETE FROM grids WHERE id=?", (gid,)); raise
    usd = _cell_usd(g); g["volume"] = 0
    for i in range(n):
        a, b = _lv(g, i)
        opn = (a >= p) if side == "long" else (b <= p)  # cells already on the profit side of the price start with a position taken at the market
        c.execute("INSERT INTO gcells(grid_id,i,open,entry,qty) VALUES(?,?,?,?,?)", (gid, i, int(opn), p if opn else 0.0, usd / p if opn else 0.0))
        if opn: g["volume"] += usd
    c.execute("UPDATE grids SET status='active', volume=? WHERE id=?", (g["volume"], gid))
    return {"id": gid, "price": p}

def _finalize(c, g, v_cents, status, volume):
    """Close the bot: the escrow is settled against system:grid so it holds exactly the bot's value, then paid out minus the trading fee."""
    gid, uid, inv = g["id"], g["user_id"], g["inv"]
    if v_cents > inv: app.post(c, None, f"grid-{gid}-adj", "system:grid", f"grid:{gid}", "USD", v_cents - inv, "Grid profit", True)
    elif v_cents < inv: app.post(c, None, f"grid-{gid}-adj", f"grid:{gid}", "system:grid", "USD", inv - v_cents, "Grid loss")
    def done(tid):
        if not c.execute("UPDATE grids SET status=?, closed=?, payout=? WHERE id=? AND status='active'", (status, time.time(), pay, gid)).rowcount: raise app.Err("not_open", 409)
    pay = 0
    if v_cents < 1:
        done(None); return 0
    fs = fx_fees.fee_split(c, uid, int(volume * 100), "grid", "USD", f"grid:{gid}")
    if fs["fee"] >= v_cents: fs = {"fee": 0, "legs": [], "after": None}  # a tiny balance never pays more than it has
    pay = v_cents - fs["fee"]
    def after(tid):
        done(tid)
        if fs["after"]: fs["after"](tid)
    app.post(c, None, f"grid-{gid}-out", f"grid:{gid}", WALLET[g["mode"]].format(uid), "USD", pay, "Grid bot payout", legs=fs["legs"], after=after)
    return pay

def _settle(c, g, liquidated=False):
    cells, p, liq = _evaluate(c, g)
    adm = _admin(c, g["user_id"])
    eq = 0 if (liq or liquidated) else _equity(g, cells, p, adm)
    return _finalize(c, g, max(0, int(eq * 100)), "liquidated" if (liq or liquidated) else "stopped", g["volume"] if not adm else 0)

def _view(c, g):
    cells = _cells(c, g["id"]); p = g["last_p"]
    out = {k: g[k] for k in ("id", "mode", "side", "symbol", "lower", "upper", "n", "lev", "inv", "status", "created", "fills", "closed", "payout")}
    out["open_cells"] = sum(1 for x in cells.values() if x["open"]); out["realized"] = int(g["realized"] * 100); out["price"] = p
    if g["status"] == "active":
        eq = int(_equity(g, cells, p, _admin(c, g["user_id"])) * 100); out["equity"] = eq; out["pnl"] = eq - g["inv"]
    else: out["pnl"] = (g["payout"] or 0) - g["inv"]
    return out

def grid_list(c, uid, d):
    out = []
    for (gid,) in c.execute("SELECT id FROM grids WHERE user_id=? AND status='active' ORDER BY id DESC", (uid,)).fetchall():
        g = _grid(c, gid)
        try:
            cells, p, liq = _evaluate(c, g)
            if liq: _settle_after_eval(c, g)
        except app.Err: pass
        g = _grid(c, gid); out.append(_view(c, g))
    for (gid,) in c.execute("SELECT id FROM grids WHERE user_id=? AND status<>'active' AND status<>'pending' ORDER BY id DESC LIMIT 10", (uid,)).fetchall(): out.append(_view(c, _grid(c, gid)))
    return out

def _settle_after_eval(c, g):
    _finalize(c, g, 0, "liquidated", g["volume"] if not _admin(c, g["user_id"]) else 0)

def grid_stop(c, uid, d):
    g = _grid(c, d.get("id") if type(d.get("id")) is int else -1, uid)
    if not g: raise app.Err("not_found", 404)
    if g["status"] != "active": raise app.Err("not_open", 409)
    pay = _settle(c, g)
    return {"payout": pay, "pnl": pay - g["inv"]}

# ---------------- Spot margin: borrow USD against your Margin wallet and buy a coin with more than you own ----------------
def _srange(sym, since):
    return timorcoins.range_since(sym, since) if sym.startswith(timorcoins.PREFIX) else derivs._range(sym, since)

def _lp(entry, lev): return entry * (1 - 0.9 / lev)

def mg_open(c, uid, d):
    sym, lev, margin, key = d.get("symbol"), d.get("lev"), d.get("cents"), app.text(d, "key", 8, 64)
    if not _ok_symbol(sym) or lev not in MG_LEVS: raise app.Err("invalid_trade")
    if type(margin) is not int or not 100 <= margin <= app.MAX_CENTS: raise app.Err("invalid_amount")
    old = c.execute("SELECT id FROM mpos WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    with timorcoins.locked():
        notional = margin * lev
        if sym.startswith(timorcoins.PREFIX): plan = timorcoins.plan_buy(sym, notional); qty, price = plan["qty"], plan["price"]  # buying moves the price like any buy
        else:
            plan = None; price = invest.quote(sym)[0]; qty = int(Decimal(notional) / 100 / Decimal(str(price)) * 10**8)
        if qty < 1: raise app.Err("amount_too_small")
        fs = fx_fees.fee_split(c, uid, notional, "margin", "USD", f"marw:{uid}")
        pid = c.execute("INSERT INTO mpos(user_id,idem,symbol,lev,qty,entry,margin,borrowed,status,opened) VALUES(?,?,?,?,?,?,?,?,'pending',?) RETURNING id",
                        (uid, key, sym, lev, qty, price, margin, notional - margin, time.time())).fetchone()[0]
        def after(tid):
            if plan: timorcoins.commit(c, sym, plan["f"])
            if fs["after"]: fs["after"](tid)
        try:
            app.post(c, uid, f"mg-{pid}-open", f"marw:{uid}", f"mg:{pid}", "USD", margin, f"Margin buy {sym}", check=lambda: derivs._check_open(c, uid, margin + fs["fee"]), legs=fs["legs"], after=after)
        except BaseException:
            c.execute("DELETE FROM mpos WHERE id=?", (pid,)); raise
        c.execute("UPDATE mpos SET status='open', opened=? WHERE id=?", (time.time(), pid))
    return {"id": pid, "entry": price, "qty": qty, "liq": _lp(price, lev)}

def _interest(row, now): return int(row["borrowed"] * MG_DAY_RATE * max(0.0, now - row["opened"]) / 86400)
_MC = "id,user_id,symbol,lev,qty,entry,margin,borrowed,status,opened"
def _mrow(c, pid, uid=None):
    r = c.execute(f"SELECT {_MC} FROM mpos WHERE id=?" + (" AND user_id=?" if uid else ""), (pid, uid) if uid else (pid,)).fetchone()
    return dict(zip(_MC.split(","), r)) if r else None

def _mclose(c, row, liquidated):
    pid, uid, sym = row["id"], row["user_id"], row["symbol"]; now = time.time()
    with timorcoins.locked():
        plan = None
        if sym.startswith(timorcoins.PREFIX):
            try: plan = timorcoins.plan_sell(sym, row["qty"], _lp(row["entry"], row["lev"]) if liquidated else None)
            except app.Err: plan = None
        if plan: proceeds, price = plan["cents"], plan["price"]
        else:
            price = _lp(row["entry"], row["lev"]) if liquidated else invest.quote(sym)[0]
            proceeds = int(Decimal(row["qty"]) / 10**8 * Decimal(str(price)) * 100)
        interest = _interest(row, now)
        v = 0 if liquidated else max(0, proceeds - row["borrowed"] - interest)
        margin = row["margin"]
        if v > margin: app.post(c, None, f"mg-{pid}-adj", "system:margin", f"mg:{pid}", "USD", v - margin, "Margin profit", True)
        elif v < margin: app.post(c, None, f"mg-{pid}-adj", f"mg:{pid}", "system:margin", "USD", margin - v, "Margin loss")
        pay = 0
        def done(tid):
            if plan: timorcoins.commit(c, sym, plan["f"])
            if not c.execute("UPDATE mpos SET status=?, closed=?, exit_price=?, pnl=?, interest=? WHERE id=? AND status='open'",
                             ("liquidated" if liquidated else "closed", now, price, pay - margin, interest, pid)).rowcount: raise app.Err("not_open", 409)
        if v < 1: done(None); return 0, v - margin
        fs = fx_fees.fee_split(c, uid, proceeds, "margin", "USD", f"mg:{pid}")
        if fs["fee"] >= v: fs = {"fee": 0, "legs": [], "after": None}
        pay = v - fs["fee"]
        def after(tid):
            done(tid)
            if fs["after"]: fs["after"](tid)
        app.post(c, None, f"mg-{pid}-out", f"mg:{pid}", f"marw:{uid}", "USD", pay, f"Margin close {sym}", legs=fs["legs"], after=after)
        return pay, pay - margin

def _meval(c, row):
    lo, _ = _srange(row["symbol"], row["opened"]) or (None, None)
    price = invest.quote(row["symbol"])[0] if not row["symbol"].startswith(timorcoins.PREFIX) else timorcoins.quote(row["symbol"])[0]
    lp = _lp(row["entry"], row["lev"])
    return price, bool(min(lo, price) <= lp if lo is not None else price <= lp), lp

def mg_close(c, uid, d):
    row = _mrow(c, d.get("id") if type(d.get("id")) is int else -1, uid)
    if not row: raise app.Err("not_found", 404)
    if row["status"] != "open": raise app.Err("not_open", 409)
    price, liq, _ = _meval(c, row)
    pay, pnl = _mclose(c, row, liq)
    return {"payout": pay, "pnl": pnl, "status": "liquidated" if liq else "closed"}

def _mview(c, row, price=None):
    now = time.time(); out = {k: row[k] for k in ("id", "symbol", "lev", "qty", "entry", "margin", "borrowed", "status", "opened")}
    out["liq"] = _lp(row["entry"], row["lev"]); out["interest"] = _interest(row, now) if row["status"] == "open" else None
    if row["status"] == "open" and price: out["price"] = price; out["pnl"] = int(Decimal(row["qty"]) / 10**8 * Decimal(str(price)) * 100) - row["borrowed"] - out["interest"] - row["margin"]
    return out

def mg_list(c, uid, d):
    out = []
    for (pid,) in c.execute("SELECT id FROM mpos WHERE user_id=? AND status='open' ORDER BY id DESC", (uid,)).fetchall():
        row = _mrow(c, pid)
        try:
            price, liq, _ = _meval(c, row)
            if liq: _mclose(c, row, True); continue
        except app.Err: price = None
        out.append(_mview(c, row, price))
    for (pid,) in c.execute("SELECT id FROM mpos WHERE user_id=? AND status IN ('closed','liquidated') ORDER BY id DESC LIMIT 10", (uid,)).fetchall():
        row = _mrow(c, pid); v = _mview(c, row); v["pnl"] = c.execute("SELECT pnl FROM mpos WHERE id=?", (pid,)).fetchone()[0]; out.append(v)
    return {"rate": MG_DAY_RATE * 100, "levs": list(MG_LEVS), "positions": out}

# ---------------- total assets ----------------
def assets_total(c, uid, d):
    """Everything the user owns, in USD cents, by place. Values that cannot be priced right now are left out and flagged."""
    out = {"spot": int(app.balance(c, f"user:{uid}", "USD")), "fut": int(app.balance(c, f"futw:{uid}", "USD")), "earn": int(app.balance(c, f"earnw:{uid}", "USD")),
           "margin_wallet": int(app.balance(c, f"marw:{uid}", "USD")), "game": int(app.balance(c, f"game:{uid}", "USD")), "partial": False}
    try:
        pf = invest.portfolio(c, uid, {}); out["coins"] = pf["value"]; out["partial"] = any(x["value"] is None for x in pf["positions"])
    except app.Err: out["coins"] = 0; out["partial"] = True
    held = 0
    for pid, sym, side, qty, entry, margin in c.execute("SELECT id,symbol,side,qty,entry,margin FROM positions WHERE user_id=? AND status='open'", (uid,)).fetchall():
        try: held += margin + derivs.pnl_of(side, entry, derivs._quote(sym)[0], qty)
        except app.Err: held += margin; out["partial"] = True
    out["fut_positions"] = max(0, held)
    out["fut_orders"] = int(c.execute("SELECT COALESCE(SUM(margin),0) FROM forders WHERE user_id=? AND status='open'", (uid,)).fetchone()[0])
    out["spot_orders"] = sum(int(app.balance(c, f"so:{r[0]}", "USD")) for r in c.execute("SELECT id FROM sorders WHERE user_id=? AND status IN ('open','pending')", (uid,)).fetchall())
    earn = 0
    for cents, apy, opened in c.execute("SELECT cents,apy,opened FROM earn WHERE user_id=? AND status='active'", (uid,)).fetchall(): earn += cents + derivs._accrued(cents, apy, opened, time.time())
    out["earn_active"] = earn
    gsum = 0
    for (gid,) in c.execute("SELECT id FROM grids WHERE user_id=? AND status='active'", (uid,)).fetchall():
        g = _grid(c, gid)
        try: gsum += max(0, int(_equity(g, _cells(c, gid), _cur(g["mode"], g["symbol"]), _admin(c, uid)) * 100))
        except app.Err: gsum += g["inv"]; out["partial"] = True
    out["grids"] = gsum
    msum = 0
    for (pid,) in c.execute("SELECT id FROM mpos WHERE user_id=? AND status='open'", (uid,)).fetchall():
        row = _mrow(c, pid)
        try: msum += max(0, row["margin"] + _mview(c, row, _meval(c, row)[0])["pnl"])
        except app.Err: msum += row["margin"]; out["partial"] = True
    out["margin_positions"] = msum
    out["total"] = (out["spot"] + out["fut"] + out["earn"] + out["margin_wallet"] + out["game"] + out["coins"] + out["fut_positions"] + out["fut_orders"]
                    + out["spot_orders"] + out["earn_active"] + out["grids"] + out["margin_positions"])
    return out

ACTIONS = {f.__name__: f for f in (grid_create, grid_list, grid_stop, mg_open, mg_list, mg_close, assets_total)}
