"""Payment requests (links), in-app notifications, support tickets."""
import secrets, time
import app, features

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests(code TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id), cents INTEGER NOT NULL,
  note TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), message TEXT NOT NULL,
  reply TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
"""

def paid(c, code):
    return c.execute("SELECT 1 FROM txns WHERE idem=?", ("request:" + code,)).fetchone() is not None

def create_request(c, uid, d):
    cents, note = d.get("cents"), d.get("note", "")
    if type(cents) is not int or not 0 < cents <= features.DAILY_LIMIT: raise app.Err("invalid_amount")
    if not isinstance(note, str) or len(note) > 140: raise app.Err("invalid_note")
    import security; security.scan(c, uid, note, "payment request")
    if features.profile(c, uid)["status"] != "approved": raise app.Err("kyc_required", 403)
    code = secrets.token_urlsafe(12)
    c.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (code, uid, cents, note, time.time() + 7 * 86400))
    return code

def view_request(c, d):
    r = c.execute("""SELECT r.cents,r.note,r.expires,u.name,u.id FROM requests r JOIN users u ON u.id=r.owner
                     WHERE r.code=?""", (app.text(d, "code", 8, 40),)).fetchone()
    if not r: raise app.Err("not_found", 404)
    status = "paid" if paid(c, d["code"]) else "expired" if r[2] < time.time() else "open"
    return {"cents": r[0], "note": r[1], "name": r[3], "owner": r[4], "status": status}

def pay_request(c, uid, d):
    q = view_request(c, d)
    if q["owner"] == uid: raise app.Err("invalid_recipient")
    if q["status"] != "open": raise app.Err("request_" + q["status"], 409)
    # one idempotency key per request: check inside post() plus a unique index across all payers
    import money
    fs = money.fee_split(c, uid, q["cents"], "transfer", "USD")
    try:
        return app.post(c, uid, "request:" + d["code"], f"user:{uid}", f"user:{q['owner']}", "USD", q["cents"], q["note"],
                        check=lambda: features.check_transfer(c, uid, q["cents"] + fs["fee"]), legs=fs["legs"], after=fs["after"])
    except app.db.IntegrityError:
        raise app.Err("request_paid", 409)

def ticket(c, uid, d):
    msg = app.text(d, "message", 5, 500)
    import security; security.scan(c, uid, msg, "ticket")
    c.execute("INSERT INTO tickets(user_id,message,created) VALUES(?,?,?)", (uid, msg, time.time()))

def tickets(c, uid=None):
    where, args = ("WHERE t.user_id=?", (uid,)) if uid else ("WHERE t.reply=''", ())
    rows = c.execute(f"SELECT t.id,u.email,t.message,t.reply FROM tickets t JOIN users u ON u.id=t.user_id {where} ORDER BY t.id DESC LIMIT 50", args)
    return [dict(zip(("id", "email", "message", "reply"), r)) for r in rows]

def reply(c, admin, d):
    if type(d.get("id")) is not int: raise app.Err("invalid_id")
    c.execute("UPDATE tickets SET reply=? WHERE id=?", (app.text(d, "reply", 2, 500), d["id"]))
    features.log(c, admin, "ticket_reply", str(d["id"]))
