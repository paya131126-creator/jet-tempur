"""E-mail confirmation at sign-up: the person must type the 6-digit code that was mailed to the address, so only real mailboxes are registered.
An account with a pending row in emailver cannot log in. Old accounts have no row, so they stay valid. Needs a mail provider (see mailer.py):
without one the check is skipped, because nobody could receive a code."""
import hashlib, hmac, os, secrets, time
import app, features, mailer

SCHEMA = "CREATE TABLE IF NOT EXISTS emailver(user_id INTEGER PRIMARY KEY, code TEXT NOT NULL, expires REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0, sent REAL NOT NULL, sends INTEGER NOT NULL DEFAULT 1, since REAL NOT NULL);"
TTL, MAX_TRIES, COOLDOWN, MAX_SENDS = 900, 5, 60, 5

def required(): return mailer.configured() and os.environ.get("EMAIL_VERIFY", "1") != "0"

def domains():
    """Allowed e-mail domains (EMAIL_DOMAINS, comma separated; default gmail.com; set it to * to allow every domain)."""
    v = os.environ.get("EMAIL_DOMAINS", "gmail.com").strip().lower()
    return None if v in ("", "*") else [x.strip() for x in v.split(",") if x.strip()]

def _h(code): return hashlib.sha256(code.encode()).hexdigest()

def unverified(c, uid): return c.execute("SELECT 1 FROM emailver WHERE user_id=?", (uid,)).fetchone() is not None

def pre_register(c, d):
    """Checks before the account is created: allowed domain, no gmail '+' aliases or dotted copies of the same mailbox, and an old unconfirmed sign-up
    for the same address is cleared (otherwise someone could block another person's address by registering it first)."""
    email = str(d.get("email", "")).strip().lower()
    if not required(): return
    local, _, dom = email.partition("@")
    allowed = domains()
    if allowed is not None and dom not in allowed: raise app.Err("email_domain")
    if dom in ("gmail.com", "googlemail.com"):
        if "+" in local: raise app.Err("email_alias")
        key = (local.replace(".", "") + "@gmail.com").replace(".", "")
        if c.execute("SELECT 1 FROM users WHERE replace(replace(email,'googlemail.com','gmail.com'),'.','')=?", (key,)).fetchone() and not c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise app.Err("email_in_use")
    row = c.execute("SELECT u.id,v.expires FROM users u JOIN emailver v ON v.user_id=u.id WHERE u.email=?", (email,)).fetchone()
    if row and row[1] < time.time():  # unconfirmed and expired: nobody ever logged in with it, so nothing is lost
        c.execute("DELETE FROM emailver WHERE user_id=?", (row[0],)); c.execute("DELETE FROM users WHERE id=?", (row[0],))

def start(c, uid, email, resend=False):
    """Creates (or renews) the code and mails it. Returns False when the mail could not be sent (the person can ask again)."""
    now = time.time()
    old = c.execute("SELECT sent,sends,since FROM emailver WHERE user_id=?", (uid,)).fetchone()
    sends = 1
    if old:
        if now - old[0] < COOLDOWN: raise app.Err("resend_wait", 429)
        sends = old[1] + 1 if now - old[2] < 3600 else 1
        if sends > MAX_SENDS: raise app.Err("resend_wait", 429)
    code = f"{secrets.randbelow(10**6):06d}"
    c.execute("DELETE FROM emailver WHERE user_id=?", (uid,))
    c.execute("INSERT INTO emailver(user_id,code,expires,tries,sent,sends,since) VALUES(?,?,?,?,?,?,?)", (uid, _h(code), now + TTL, 0, now, sends, old[2] if old and sends > 1 else now))
    try:
        mailer.send(email, "TIMOR PAY: kódigu verifikasaun / verification code",
                    f"Kódigu verifikasaun: {code}\nValidu minutu {TTL // 60}. Se la'ós ita mak rejista, ignora email ne'e.\n\nVerification code: {code}\nValid for {TTL // 60} minutes. If you did not sign up, ignore this e-mail.")
        return True
    except app.Err: return False

def verify(c, d):
    email, code = app.text(d, "email", 5).lower(), app.text(d, "code", 6, 6)
    row = c.execute("SELECT u.id,v.code,v.expires,v.tries FROM users u JOIN emailver v ON v.user_id=u.id WHERE u.email=?", (email,)).fetchone()
    if not row: raise app.Err("bad_code", 400)
    uid, h, exp, tries = row
    if tries >= MAX_TRIES or exp < time.time(): raise app.Err("code_locked", 429)
    if not hmac.compare_digest(_h(code), h):
        c.execute("UPDATE emailver SET tries=tries+1 WHERE user_id=?", (uid,)); raise app.Err("bad_code", 400)
    c.execute("DELETE FROM emailver WHERE user_id=?", (uid,)); features.log(c, uid, "email_verified", "")

def resend(c, d):
    email = app.text(d, "email", 5).lower()
    row = c.execute("SELECT u.id FROM users u JOIN emailver v ON v.user_id=u.id WHERE u.email=?", (email,)).fetchone()
    if row: start(c, row[0], email, True)  # the answer is the same whether or not the address exists
