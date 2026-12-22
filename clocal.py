"""Crypto Lokal wallet tools: an internal address for every coin, sending coins to another TimorPay user, and converting one local coin into another.
These addresses are INTERNAL to TimorPay. They are not on any blockchain, so nothing can be deposited from or withdrawn to the outside world."""
import re, secrets, time
from decimal import Decimal
import app, features, invest, timorcoins
import money as fx_fees

SCHEMA = """CREATE TABLE IF NOT EXISTS caddr(addr TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), symbol TEXT NOT NULL, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS caddr_user ON caddr(user_id, symbol);
CREATE TABLE IF NOT EXISTS ctransfers(id INTEGER PRIMARY KEY, idem TEXT NOT NULL, from_user INTEGER NOT NULL REFERENCES users(id), to_user INTEGER NOT NULL REFERENCES users(id),
  symbol TEXT NOT NULL, qty BIGINT NOT NULL, cents BIGINT NOT NULL, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ctransfers_idem ON ctransfers(from_user, idem);
CREATE INDEX IF NOT EXISTS ctransfers_to ON ctransfers(to_user, symbol);
CREATE TABLE IF NOT EXISTS cconvs(id INTEGER PRIMARY KEY, idem TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id), from_sym TEXT NOT NULL, to_sym TEXT NOT NULL,
  qty_from BIGINT NOT NULL, qty_to BIGINT NOT NULL, cents BIGINT NOT NULL, fee BIGINT NOT NULL, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS cconvs_idem ON cconvs(user_id, idem);"""
ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ADDR = re.compile(r"^[A-Z]{3,6}-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")

def _sym(v):
    if not (isinstance(v, str) and v.startswith(timorcoins.PREFIX)): raise app.Err("invalid_trade")
    timorcoins._coin(v); return v

def _approved(c, uid):
    if features.profile(c, uid)["status"] != "approved" and not invest._admin(c, uid): raise app.Err("kyc_required", 403)

def _free(c, uid, sym, qty):
    if type(qty) is not int or qty < 1: raise app.Err("invalid_amount")
    if invest._position(c, uid, sym) - invest._reserved(c, uid, sym) < qty: raise app.Err("insufficient_holdings")

def _addr(c, uid, sym):
    r = c.execute("SELECT addr FROM caddr WHERE user_id=? AND symbol=?", (uid, sym)).fetchone()
    if r: return r[0]
    for _ in range(5):
        a = sym[len(timorcoins.PREFIX):] + "-" + "-".join("".join(secrets.choice(ALPHA) for _ in range(4)) for _ in range(3))
        if c.execute("INSERT INTO caddr(addr,user_id,symbol,created) VALUES(?,?,?,?) ON CONFLICT DO NOTHING", (a, uid, sym, time.time())).rowcount: return a
        r = c.execute("SELECT addr FROM caddr WHERE user_id=? AND symbol=?", (uid, sym)).fetchone()
        if r: return r[0]
    raise app.Err("server_error", 500)

def coin_addr(c, uid, d):
    sym = _sym(d.get("symbol")); return {"symbol": sym, "address": _addr(c, uid, sym), "internal": True}

def coin_send(c, uid, d):
    sym, key, to, qty = _sym(d.get("symbol")), app.text(d, "key", 8, 64), (d.get("to") or "").strip().upper(), d.get("qty")
    old = c.execute("SELECT id FROM ctransfers WHERE from_user=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0]}
    if not ADDR.match(to): raise app.Err("invalid_address")
    r = c.execute("SELECT user_id,symbol FROM caddr WHERE addr=?", (to,)).fetchone()
    if not r: raise app.Err("invalid_address")
    if r[1] != sym: raise app.Err("wrong_coin_address")  # like a real network: an address only accepts its own coin
    if r[0] == uid: raise app.Err("self_transfer")
    if c.execute("SELECT 1 FROM freezes WHERE user_id=?", (uid,)).fetchone(): raise app.Err("account_frozen", 403)
    _approved(c, uid); _free(c, uid, sym, qty)
    price, _ = invest.quote(sym); cents = int(Decimal(qty) / 10**8 * Decimal(str(price)) * 100)
    fs = fx_fees.fee_split(c, uid, cents, "coin_send", "USD")  # the fee is paid in USD from the sender's wallet
    tid = c.execute("INSERT INTO ctransfers(idem,from_user,to_user,symbol,qty,cents,created) VALUES(?,?,?,?,?,?,?) RETURNING id", (key, uid, r[0], sym, qty, cents, time.time())).fetchone()[0]
    if fs["legs"]:
        (s0, d0, cur, amt), rest = fs["legs"][0], fs["legs"][1:]
        try: app.post(c, uid, f"cs-{tid}", s0, d0, cur, amt, f"Send {sym} fee", check=lambda: features.check_transfer(c, uid, fs["fee"]), legs=rest, after=fs["after"])
        except BaseException:
            c.execute("DELETE FROM ctransfers WHERE id=?", (tid,)); raise
    features.log(c, uid, "coin_send", f"{sym} {qty} to user {r[0]}")
    return {"id": tid}

def coin_history(c, uid, d):
    sym = d.get("symbol"); q, a = "SELECT id,from_user,to_user,symbol,qty,created FROM ctransfers WHERE (from_user=? OR to_user=?)", [uid, uid]
    if isinstance(sym, str): q += " AND symbol=?"; a.append(sym)
    out = [{"id": r[0], "dir": "out" if r[1] == uid else "in", "symbol": r[3], "qty": r[4], "created": r[5]} for r in c.execute(q + " ORDER BY id DESC LIMIT 15", a).fetchall()]
    cv = c.execute("SELECT id,from_sym,to_sym,qty_from,qty_to,created FROM cconvs WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,)).fetchall()
    return {"transfers": out, "converts": [{"id": r[0], "from": r[1], "to": r[2], "qty_from": r[3], "qty_to": r[4], "created": r[5]} for r in cv]}

def coin_convert(c, uid, d):
    with timorcoins.locked(): return _convert(c, uid, d)

def _convert(c, uid, d):
    a, b, key, qty = _sym(d.get("from")), _sym(d.get("to")), app.text(d, "key", 8, 64), d.get("qty")
    if a == b: raise app.Err("invalid_trade")
    old = c.execute("SELECT id,qty_to FROM cconvs WHERE user_id=? AND idem=?", (uid, key)).fetchone()
    if old: return {"id": old[0], "qty": old[1]}
    _approved(c, uid); _free(c, uid, a, qty)
    sa = timorcoins.plan_sell(a, qty); cents, pa = sa["cents"], sa["price"]  # selling A pushes A down, buying B pushes B up
    if cents < 100: raise app.Err("amount_too_small")  # at least 1 USD
    bb = timorcoins.plan_buy(b, cents); qb, pb = bb["qty"], bb["price"]
    fin = lambda: (timorcoins.commit(c, a, sa["f"]), timorcoins.commit(c, b, bb["f"]))
    fs = fx_fees.fee_split(c, uid, cents, "convert", "USD")
    cid = c.execute("INSERT INTO cconvs(idem,user_id,from_sym,to_sym,qty_from,qty_to,cents,fee,created) VALUES(?,?,?,?,?,?,?,?,?) RETURNING id", (key, uid, a, b, qty, qb, cents, fs["fee"], time.time())).fetchone()[0]
    sell, buy = invest._trade_row(c, uid, a, "sell", qty, pa, cents), invest._trade_row(c, uid, b, "buy", qb, pb, cents)
    try:
        if fs["legs"]:  # the fee is the only money that moves: first leg is the main post, the rest ride along
            (s0, d0, cur, amt), rest = fs["legs"][0], fs["legs"][1:]
            def after(tid):
                sell(tid); buy(tid); fin()
                if fs["after"]: fs["after"](tid)
            app.post(c, uid, f"cv-{cid}", s0, d0, cur, amt, f"Convert {a} to {b}", check=lambda: features.check_transfer(c, uid, fs["fee"]) if not invest._admin(c, uid) else None, legs=rest, after=after)
        else: sell(None); buy(None); fin()
    except BaseException:
        c.execute("DELETE FROM cconvs WHERE id=?", (cid,)); raise
    return {"id": cid, "qty": qb, "fee": fs["fee"]}

ACTIONS = {f.__name__: f for f in (coin_addr, coin_send, coin_history, coin_convert)}
