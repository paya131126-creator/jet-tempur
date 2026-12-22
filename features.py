"""Profile, KYC review, admin tools, password change, statements."""
import csv, datetime, io, os, secrets, time
import app

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles(user_id INTEGER PRIMARY KEY REFERENCES users(id), legal_name TEXT NOT NULL,
  birth TEXT NOT NULL, phone TEXT NOT NULL, country TEXT NOT NULL, address TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, actor INTEGER, action TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
"""
DAILY_LIMIT = 500_00
NEW_ACCOUNT_LIMIT = 50_00

def log(c, actor, action, detail=""):
    c.execute("INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,?)", (actor, action, detail, time.time()))

def is_admin(email):
    return bool(os.environ.get("ADMIN_EMAIL")) and email == os.environ["ADMIN_EMAIL"].strip().lower()

def ensure_admin(c):
    """Admin comes only from environment variables, never from public registration."""
    email, pw = os.environ.get("ADMIN_EMAIL", "").strip().lower(), os.environ.get("ADMIN_PASSWORD", "")
    if not email: return
    if len(pw) < 10: raise SystemExit("ADMIN_PASSWORD must have 10+ characters")
    salt = secrets.token_bytes(16)
    c.execute("INSERT INTO users(email,name,salt,hash) VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET salt=excluded.salt, hash=excluded.hash",
              (email, "Admin", salt, app.pw_hash(pw, salt)))

def profile(c, uid):
    r = c.execute("SELECT legal_name,birth,phone,country,address,status,reason FROM profiles WHERE user_id=?", (uid,)).fetchone()
    return dict(zip(("legal_name", "birth", "phone", "country", "address", "status", "reason"), r)) if r else {"status": "none"}

def submit_kyc(c, uid, d):
    if profile(c, uid)["status"] in ("pending", "approved"): raise app.Err("kyc_locked", 409)
    values = [app.text(d, k, 2, 160) for k in ("legal_name", "birth", "phone", "country", "address")]
    try:
        born = datetime.date.fromisoformat(values[1])
    except ValueError:
        raise app.Err("invalid_birth")
    today = datetime.date.today()
    if today.year - born.year - ((today.month, today.day) < (born.month, born.day)) < 18: raise app.Err("underage")
    c.execute("INSERT INTO profiles VALUES(?,?,?,?,?,?,'pending','',?) ON CONFLICT(user_id) DO UPDATE SET legal_name=excluded.legal_name, birth=excluded.birth, phone=excluded.phone, country=excluded.country, address=excluded.address, status='pending', reason='', updated=excluded.updated", (uid, *values, time.time()))
    log(c, uid, "kyc_submitted")

def check_transfer(c, uid, cents, currency="USD"):
    import money
    if profile(c, uid)["status"] != "approved": raise app.Err("kyc_required", 403)
    rows = c.execute("""SELECT e.currency,COALESCE(-SUM(e.cents),0) FROM entries e JOIN txns t ON t.id=e.txn_id
                        WHERE e.account=? AND e.cents<0 AND t.created>? AND substr(t.note,1,3)<>'FX ' AND substr(t.note,1,5)<>'Earn ' GROUP BY e.currency""",
                     (f"user:{uid}", time.time() - 86400)).fetchall()
    spent = sum(money.usd_value(cur, s) for cur, s in rows)  # daily limit counted in USD
    if spent + money.usd_value(currency, cents) > DAILY_LIMIT: raise app.Err("daily_limit")
    r = c.execute("SELECT updated FROM profiles WHERE user_id=? AND status='approved'", (uid,)).fetchone()
    if r and time.time() - r[0] < 86400 and spent + money.usd_value(currency, cents) > NEW_ACCOUNT_LIMIT: raise app.Err("new_account_limit")  # first 24 h after approval: lower limit

def change_password(c, uid, d):
    old, new = app.text(d, "old", 1, 128), app.text(d, "new", 10, 128)
    salt, h = c.execute("SELECT salt,hash FROM users WHERE id=?", (uid,)).fetchone()
    if not app.hmac.compare_digest(app.pw_hash(old, salt), h): raise app.Err("bad_password", 403)
    import security; r = c.execute("SELECT email,name FROM users WHERE id=?", (uid,)).fetchone(); security.check_password(new, r[0], r[1])
    salt = secrets.token_bytes(16)
    c.execute("UPDATE users SET salt=?, hash=? WHERE id=?", (salt, app.pw_hash(new, salt), uid))
    c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    log(c, uid, "password_changed")

def pending(c):
    rows = c.execute("""SELECT u.id,u.email,p.legal_name,p.birth,p.phone,p.country,p.address FROM profiles p
                        JOIN users u ON u.id=p.user_id WHERE p.status='pending' OR EXISTS(SELECT 1 FROM idchecks i WHERE i.user_id=u.id AND i.status='pending') ORDER BY p.updated""")
    import idcheck
    out = [dict(zip(("id", "email", "legal_name", "birth", "phone", "country", "address"), r)) for r in rows]
    for u in out: u["idv"] = idcheck.summary(c, u["id"])
    return out

def review(c, admin, d):
    uid, ok, reason = d.get("id"), d.get("approve"), d.get("reason", "")
    if type(uid) is not int or type(ok) is not bool or not isinstance(reason, str) or len(reason) > 200:
        raise app.Err("invalid_review")
    if not ok and not reason.strip(): raise app.Err("reason_required")
    import idcheck
    if profile(c, uid)["status"] == "approved":  # approved before the ID check existed: only the ID check is judged now
        if not c.execute("SELECT 1 FROM idchecks WHERE user_id=? AND status='pending'", (uid,)).fetchone(): raise app.Err("not_pending", 409)
        idcheck.finish(c, uid, ok); log(c, admin, "id_approved" if ok else "id_rejected", f"user:{uid} {reason.strip()}"); return
    if ok: idcheck.require_for_approval(c, uid)  # no approval without an ID document and a face test
    n = c.execute("UPDATE profiles SET status=?, reason=?, updated=? WHERE user_id=? AND status='pending'",
                  ("approved" if ok else "rejected", "" if ok else reason.strip(), time.time(), uid)).rowcount
    if not n: raise app.Err("not_pending", 409)
    idcheck.finish(c, uid, ok)
    log(c, admin, "kyc_approved" if ok else "kyc_rejected", f"user:{uid}")

def sandbox_credit(c, admin, d):
    email = app.text(d, "email").lower()
    row = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if not row or profile(c, row[0])["status"] != "approved": raise app.Err("user_not_approved")
    app.post(c, admin, app.text(d, "key", 8, 64), "system:sandbox", f"user:{row[0]}", "USD", 50_00,
             "SANDBOX test credit (not real money)", allow_negative=True)
    log(c, admin, "sandbox_credit", f"user:{row[0]}")

def statement_csv(c, uid):
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["SANDBOX - not real money"]); w.writerow(["date_utc", "reference", "currency", "amount", "note"])
    for x in app.history(c, uid, 10000):
        note = "'" + x["note"] if x["note"][:1] in ("=", "+", "-", "@", "\t", "\r") else x["note"]
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(x["created"])), x["ref"], x["currency"], f"{x['cents']/100:.2f}", note])
    return out.getvalue().encode("utf-8")

def report_csv(c):
    """Daily ledger totals (UTC) for administrators."""
    days = {}
    for created, currency, cents in c.execute("SELECT t.created,e.currency,e.cents FROM entries e JOIN txns t ON t.id=e.txn_id WHERE e.cents>0").fetchall():
        key = (time.strftime("%Y-%m-%d", time.gmtime(created)), currency)
        n, total = days.get(key, (0, 0))
        days[key] = (n + 1, total + cents)
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["SANDBOX - not real money"]); w.writerow(["date_utc", "currency", "transactions", "total"])
    for (day, currency), (n, total) in sorted(days.items()):
        w.writerow([day, currency, n, f"{total/100:.2f}"])
    return out.getvalue().encode("utf-8")

def users(c, admin):
    """Admin-only list. Never returns password hashes. Every view is audited."""
    rows = c.execute("""SELECT u.id,u.name,u.email,p.status,p.legal_name,p.birth,p.phone,p.country,p.address,
                        (SELECT COALESCE(SUM(e.cents),0) FROM entries e WHERE e.account='user:'||u.id AND e.currency='USD')
                        FROM users u LEFT JOIN profiles p ON p.user_id=u.id ORDER BY u.id DESC LIMIT 500""").fetchall()
    log(c, admin, "users_viewed", str(len(rows)))
    keys = ("id", "name", "email", "status", "legal_name", "birth", "phone", "country", "address", "cents")
    return [dict(zip(keys, r)) for r in rows]

ADMIN_MAX = 10_000_00  # per action, sandbox money only

def _amount(d):
    cents = d.get("cents")
    if type(cents) is not int or not 0 < cents <= ADMIN_MAX: raise app.Err("invalid_amount")
    return cents

def topup(c, admin, d):
    """Create sandbox balance in the admin's own wallet."""
    cents = _amount(d)
    app.post(c, admin, app.text(d, "key", 8, 64), "system:sandbox", f"user:{admin}", "USD", cents,
             "SANDBOX top-up (not real money)", allow_negative=True)
    log(c, admin, "sandbox_topup", str(cents))

def grant(c, admin, d):
    """Share the admin's sandbox balance with a registered user; it cannot go below zero."""
    cents = _amount(d)
    row = c.execute("SELECT id FROM users WHERE email=?", (app.text(d, "email").lower(),)).fetchone()
    if not row or row[0] == admin: raise app.Err("invalid_recipient")
    app.post(c, admin, app.text(d, "key", 8, 64), f"user:{admin}", f"user:{row[0]}", "USD", cents,
             "SANDBOX from admin (not real money)")
    log(c, admin, "sandbox_grant", f"user:{row[0]} {cents}")
