"""Fees (0.11%), invite commissions (0.01%), currency conversion with live rates, spending insights."""
import json, os, secrets, time, urllib.request
from decimal import Decimal
import app, features

SCHEMA = """
CREATE TABLE IF NOT EXISTS invites(user_id INTEGER PRIMARY KEY REFERENCES users(id), code TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS referrals(user_id INTEGER PRIMARY KEY REFERENCES users(id), inviter INTEGER NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS fees(id INTEGER PRIMARY KEY, txn_id INTEGER NOT NULL REFERENCES txns(id), payer INTEGER NOT NULL,
  currency TEXT NOT NULL, base INTEGER NOT NULL, fee INTEGER NOT NULL, admin_cents INTEGER NOT NULL,
  ref_user INTEGER, ref_cents INTEGER NOT NULL, kind TEXT NOT NULL);
"""
CURRENCIES = app.CURRENCIES

# ---------- fees ----------
def fee_of(cents):
    """0.11% of the amount, rounded to the nearest cent (tiny amounts cost nothing)."""
    return (cents * 11 + 5000) // 10000

def admin_account(c):
    row = c.execute("SELECT id FROM users WHERE email=?", (os.environ.get("ADMIN_EMAIL", "").strip().lower(),)).fetchone()
    return f"user:{row[0]}" if row else "system:fees"

def fee_split(c, payer, base, kind, currency, source=None):
    """Total 0.11%. Without an inviter the admin gets all of it; with one, the inviter gets 0.01% and the admin 0.10%."""
    none = {"fee": 0, "legs": [], "after": None}
    email = c.execute("SELECT email FROM users WHERE id=?", (payer,)).fetchone()
    if not email or features.is_admin(email[0]): return none  # the admin pays no fee
    fee = fee_of(base)
    if not fee: return none
    source = source or f"user:{payer}"
    inv = c.execute("SELECT inviter FROM referrals WHERE user_id=?", (payer,)).fetchone()
    ref = min(base // 10000, fee) if inv else 0
    admin = fee - ref
    legs = []
    if admin: legs.append((source, admin_account(c), currency, admin))
    if ref: legs.append((source, f"user:{inv[0]}", currency, ref))
    def after(tid):
        c.execute("INSERT INTO fees(txn_id,payer,currency,base,fee,admin_cents,ref_user,ref_cents,kind) VALUES(?,?,?,?,?,?,?,?,?)",
                  (tid, payer, currency, base, fee, admin, inv[0] if ref else None, ref, kind))
    return {"fee": fee, "legs": legs, "after": after}

# ---------- invites ----------
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

def find_inviter(c, code):
    if code in (None, ""): return None
    if not isinstance(code, str) or len(code) > 20: raise app.Err("invalid_invite")
    row = c.execute("SELECT user_id FROM invites WHERE code=?", (code.strip().upper(),)).fetchone()
    if not row: raise app.Err("invalid_invite")
    return row[0]

def invite(c, uid, d):
    row = c.execute("SELECT code FROM invites WHERE user_id=?", (uid,)).fetchone()
    while not row:
        code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        try:
            c.execute("INSERT INTO invites(user_id,code) VALUES(?,?)", (uid, code))
        except app.db.IntegrityError:
            pass
        row = c.execute("SELECT code FROM invites WHERE user_id=?", (uid,)).fetchone()
    invited = c.execute("SELECT COUNT(*) FROM referrals WHERE inviter=?", (uid,)).fetchone()[0]
    earned = dict(c.execute("SELECT currency,SUM(ref_cents) FROM fees WHERE ref_user=? GROUP BY currency", (uid,)).fetchall())
    return {"code": row[0], "invited": invited, "earned": earned}

# ---------- live exchange rates (no invented rates) ----------
_cache = {"t": 0.0, "rates": None, "date": "", "source": ""}
SOURCES = [os.environ.get("FX_URL") or "https://api.frankfurter.dev/v1/latest?base=USD",
           "https://open.er-api.com/v6/latest/USD"]

def rates():
    """Returns ({currency: units per 1 USD}, date, source host). Fails closed when no provider answers."""
    if _cache["rates"] and time.time() - _cache["t"] < 3600:
        return _cache["rates"], _cache["date"], _cache["source"]
    for url in SOURCES:
        try:
            with urllib.request.urlopen(url, timeout=6) as r:
                j = json.load(r)
            rt = {k: float(v) for k, v in j["rates"].items() if k in CURRENCIES and float(v) > 0}
            rt["USD"] = 1.0
            if len(rt) < 3: continue
            date = j.get("date") or str(j.get("time_last_update_utc", ""))[:16]
            _cache.update(t=time.time(), rates=rt, date=date, source=url.split("/")[2])
            return rt, date, _cache["source"]
        except Exception:
            continue
    if _cache["rates"] and time.time() - _cache["t"] < 86400:  # a day-old rate is still better than a guess; shown with its date
        return _cache["rates"], _cache["date"], _cache["source"]
    raise app.Err("fx_unavailable", 503)

def usd_value(currency, cents):
    if currency == "USD": return cents
    return int(Decimal(cents) / Decimal(str(rates()[0][currency])))

def _calc(c, uid, d):
    a, b, cents = d.get("from"), d.get("to"), d.get("cents")
    if a not in CURRENCIES or b not in CURRENCIES or a == b: raise app.Err("currency_unavailable")
    if type(cents) is not int or not 0 < cents <= 10**12: raise app.Err("invalid_amount")
    rt, date, source = rates()
    if a not in rt or b not in rt: raise app.Err("currency_unavailable")
    fs = fee_split(c, uid, cents, "convert", a)
    net = cents - fs["fee"]
    rate = Decimal(str(rt[b])) / Decimal(str(rt[a]))
    out = int(Decimal(net) * rate)  # rounded down, never in the platform's disfavour or the user's by a cent
    if out < 1: raise app.Err("amount_too_small")
    return {"from": a, "to": b, "cents": cents, "fee": fs["fee"], "net": net, "out": out, "rate": float(rate),
            "date": date, "source": source}, fs

def fxquote(c, uid, d):
    return _calc(c, uid, d)[0]

def convert(c, uid, d):
    if features.profile(c, uid)["status"] != "approved": raise app.Err("kyc_required", 403)
    q, fs = _calc(c, uid, d)
    key = app.text(d, "key", 8, 64)
    ref = app.post(c, uid, key, f"user:{uid}", "system:fx", q["from"], q["net"], f"FX {q['from']}>{q['to']} @{q['rate']:.6g}",
                   legs=fs["legs"] + [("system:fx", f"user:{uid}", q["to"], q["out"])], after=fs["after"])
    return {"ref": ref, **q}

# ---------- insights ----------
def insights(c, uid, d):
    days = 30
    now = time.time()
    since = now - days * 86400
    rows = c.execute("""SELECT t.id,t.created,t.note,e.currency,e.cents FROM entries e JOIN txns t ON t.id=e.txn_id
                        WHERE e.account=? AND t.created>? ORDER BY t.created LIMIT 5000""", (f"user:{uid}", since)).fetchall()
    partial = False
    def usd(cur, cents):
        nonlocal partial
        try: return usd_value(cur, cents)
        except app.Err:
            partial = True; return 0
    series = {time.strftime("%Y-%m-%d", time.gmtime(now - i * 86400)): [0, 0] for i in range(days - 1, -1, -1)}
    tot = {"in": 0, "out": 0, "market_spent": 0, "sales": 0, "conversions": 0, "invest_buy": 0, "invest_sell": 0}
    fx_txns = set()
    for tid, created, note, cur, cents in rows:
        if note.startswith("FX "):
            fx_txns.add(tid)
            continue
        v = usd(cur, abs(cents))
        day = series.get(time.strftime("%Y-%m-%d", time.gmtime(created)))
        if cents > 0:
            tot["in"] += v
            if note.endswith(" seller"): tot["sales"] += v
            if note.startswith(("Sell ", "Futures ", "Earn ")): tot["invest_sell"] += v
            if day: day[0] += v
        else:
            tot["out"] += v
            if note.startswith("Order #"): tot["market_spent"] += v
            if note.startswith(("Buy ", "Futures ", "Earn ")): tot["invest_buy"] += v
            if day: day[1] += v
    tot["conversions"] = len(fx_txns)
    frows = c.execute("""SELECT f.payer,f.currency,f.fee,f.ref_user,f.ref_cents,f.kind FROM fees f JOIN txns t ON t.id=f.txn_id
                         WHERE t.created>? AND (f.payer=? OR f.ref_user=?)""", (since, uid, uid)).fetchall()
    fees_paid = commission = fee_in_out = 0
    for payer, cur, fee, ref_user, ref_cents, kind in frows:
        if payer == uid:
            fees_paid += usd(cur, fee)
            if kind == "transfer": fee_in_out += usd(cur, fee)
        if ref_user == uid: commission += usd(cur, ref_cents)
    tot.update(fees_paid=fees_paid, commission=commission,
               transfers=max(0, tot["out"] - tot["market_spent"] - tot["invest_buy"] - fee_in_out))
    return {"days": [[k, v[0], v[1]] for k, v in series.items()], "totals": tot, "partial": partial, "unit": "USD"}

ACTIONS = {f.__name__: f for f in (fxquote, convert, insights, invite)}
