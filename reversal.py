"""Admin reversal of a wrong transfer. The ledger is never edited: a new transfer in the opposite direction is posted, linked to the original, with the
admin's written reason. It shows in both users' history, is written to the audit log, and a transfer can be reversed once, within REVERSAL_DAYS."""
import json, time
import app, features

SCHEMA = """CREATE TABLE IF NOT EXISTS reversals(id INTEGER PRIMARY KEY, orig_ref TEXT UNIQUE NOT NULL, rev_ref TEXT NOT NULL, admin_id INTEGER NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL);"""
REVERSAL_DAYS = 30

def _admin(c, uid):
    r = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
    if not r or not features.is_admin(r[0]): raise app.Err("forbidden", 403)

def _uid(acct): return int(acct.split(":", 1)[1])

def _transfers(c, ref=None):
    """Plain user-to-user transfers, newest first: (ref, created, note, source, dest, cents, currency). Fee legs, if any, are not part of what is reversed."""
    q = "SELECT ref,created,note,request FROM txns WHERE substr(request,1,7)='[\"user:' AND " + ("ref=?" if ref else "id>0") + " ORDER BY id DESC LIMIT 400"
    out = []
    for rf, cr, note, req in c.execute(q, (ref,) if ref else ()).fetchall():
        try: s, d, cur, cents = json.loads(req)[:4]
        except ValueError: continue
        if isinstance(s, str) and isinstance(d, str) and s.startswith("user:") and d.startswith("user:") and s != d and type(cents) is int: out.append((rf, cr, note, s, d, cents, cur))
    return out

def _row(c, r, names):
    reversed_ = c.execute("SELECT 1 FROM reversals WHERE orig_ref=?", (r[0],)).fetchone() is not None
    return {"ref": r[0], "created": r[1], "note": r[2], "from": names.get(_uid(r[3]), "?"), "to": names.get(_uid(r[4]), "?"), "cents": r[5], "currency": r[6],
            "reversed": reversed_ or r[2].startswith("Reversal of "), "expired": time.time() - r[1] > REVERSAL_DAYS * 86400}

def rv_list(c, uid, d):
    _admin(c, uid)
    rows, em = _transfers(c), d.get("email")
    if isinstance(em, str) and em.strip():
        u = c.execute("SELECT id FROM users WHERE lower(email)=?", (em.strip().lower(),)).fetchone()
        if not u: return []
        rows = [r for r in rows if f"user:{u[0]}" in (r[3], r[4])]
    rows = rows[:50]
    ids = {_uid(a) for r in rows for a in (r[3], r[4])}
    names = {i: (c.execute("SELECT email FROM users WHERE id=?", (i,)).fetchone() or ("?",))[0] for i in ids}
    return [_row(c, r, names) for r in rows]

def rv_reverse(c, uid, d):
    _admin(c, uid)
    ref, reason = d.get("ref"), d.get("reason")
    if not isinstance(ref, str) or not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 140: raise app.Err("invalid_reason")
    found = _transfers(c, ref)
    if not found: raise app.Err("not_found", 404)  # only a plain user-to-user transfer can be reversed
    r = found[0]
    if r[2].startswith("Reversal of "): raise app.Err("already_reversed", 409)
    if c.execute("SELECT 1 FROM reversals WHERE orig_ref=?", (ref,)).fetchone(): raise app.Err("already_reversed", 409)
    if time.time() - r[1] > REVERSAL_DAYS * 86400: raise app.Err("reversal_expired", 409)
    sender, recipient, cents, cur = r[3], r[4], r[5], r[6]
    def after(tid):
        c.execute("INSERT INTO reversals(orig_ref,rev_ref,admin_id,reason,created) VALUES(?,?,?,?,?)", (ref, f"tid:{tid}", uid, reason.strip(), time.time()))
        features.log(c, uid, "tx_reverse", f"{ref} {cents} {cur} {recipient} -> {sender}: {reason.strip()}")
    rev = app.post(c, uid, f"reverse-{ref}", recipient, sender, cur, cents, f"Reversal of {ref}: {reason.strip()}"[:200], after=after)  # the recipient must still hold the money
    c.execute("UPDATE reversals SET rev_ref=? WHERE orig_ref=?", (rev, ref))
    return {"ref": rev, "cents": cents, "currency": cur}

ACTIONS = {f.__name__: f for f in (rv_list, rv_reverse)}
