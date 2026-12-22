"""Two-factor login with authenticator apps (TOTP, RFC 6238) and one-time recovery codes."""
import base64, hashlib, hmac, json, os, secrets, struct, time, urllib.request
import app, features

SCHEMA = """
CREATE TABLE IF NOT EXISTS email_otp(user_id INTEGER PRIMARY KEY REFERENCES users(id), enabled INTEGER NOT NULL DEFAULT 0,
  hash TEXT NOT NULL, expires REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0, sent REAL NOT NULL);
CREATE TABLE IF NOT EXISTS totp(user_id INTEGER PRIMARY KEY REFERENCES users(id), secret TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0, last_step INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS recovery(user_id INTEGER NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(user_id, hash));
"""

def code_at(secret, step):
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[offset:offset + 4])[0] & 0x7fffffff) % 10**6:06d}"

def digest(code): return hashlib.sha256(code.encode()).hexdigest()

def enabled(c, uid):
    return c.execute("SELECT 1 FROM totp WHERE user_id=? AND enabled=1", (uid,)).fetchone() is not None

def use_totp(c, uid, code):
    """Accept the current code (+/- 30 s) once only."""
    secret, last = c.execute("SELECT secret,last_step FROM totp WHERE user_id=?", (uid,)).fetchone()
    now = int(time.time() // 30)
    for step in (now - 1, now, now + 1):
        if step > last and hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            return c.execute("UPDATE totp SET last_step=? WHERE user_id=? AND last_step<?", (step, uid, step)).rowcount == 1
    return False

def check(c, uid, code):
    code = code.replace(" ", "").lower()
    if use_totp(c, uid, code): return True
    return c.execute("DELETE FROM recovery WHERE user_id=? AND hash=?", (uid, digest(code))).rowcount == 1

def password_ok(c, uid, d):
    salt, h = c.execute("SELECT salt,hash FROM users WHERE id=?", (uid,)).fetchone()
    if not hmac.compare_digest(app.pw_hash(app.text(d, "password", 1, 128), salt), h): raise app.Err("bad_password", 403)

def setup(c, uid, d):
    password_ok(c, uid, d)
    if enabled(c, uid): raise app.Err("mfa_already_on", 409)
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    c.execute("INSERT INTO totp(user_id,secret) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET secret=excluded.secret, last_step=0",
              (uid, secret))
    email = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]
    return {"secret": secret, "uri": f"otpauth://totp/TIMOR%20PAY:{email}?secret={secret}&issuer=TIMOR%20PAY"}

def enable(c, uid, d):
    row = c.execute("SELECT enabled FROM totp WHERE user_id=?", (uid,)).fetchone()
    if not row or row[0]: raise app.Err("not_allowed", 409)
    if not use_totp(c, uid, app.text(d, "code", 6, 10).replace(" ", "")): raise app.Err("wrong_code")
    c.execute("UPDATE totp SET enabled=1 WHERE user_id=?", (uid,))
    codes = [secrets.token_hex(5) for _ in range(8)]
    c.execute("DELETE FROM recovery WHERE user_id=?", (uid,))
    for x in codes: c.execute("INSERT INTO recovery VALUES(?,?)", (uid, digest(x)))
    features.log(c, uid, "mfa_enabled")
    return {"recovery": codes}

def send_mail(to, code):
    import mailer
    mailer.send(to, "TIMOR PAY: OTP", f"Kodigu / Code: {code}\nValido ba minutu 10. La bele fahe. / Valid 10 minutes. Do not share.")

def mail_on(c, uid):
    return c.execute("SELECT 1 FROM email_otp WHERE user_id=? AND enabled=1", (uid,)).fetchone() is not None

def send_code(c, uid):
    row = c.execute("SELECT sent,expires FROM email_otp WHERE user_id=?", (uid,)).fetchone()
    now = time.time()
    if row and now - row[0] < 60 and row[1] > now: return  # the last code is still on its way
    code = f"{secrets.randbelow(10**6):06d}"
    send_mail(c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0], code)
    c.execute("""INSERT INTO email_otp(user_id,hash,expires,sent) VALUES(?,?,?,?) ON CONFLICT(user_id)
                 DO UPDATE SET hash=excluded.hash, expires=excluded.expires, sent=excluded.sent, tries=0""",
              (uid, digest(code), now + 600, now))

def mail_check(c, uid, code):
    """One use, 10 minutes, 5 tries."""
    n = c.execute("UPDATE email_otp SET tries=tries+1 WHERE user_id=? AND expires>? AND tries<5", (uid, time.time())).rowcount
    if not n: return False
    return c.execute("UPDATE email_otp SET expires=0 WHERE user_id=? AND hash=? AND expires>0",
                     (uid, digest(code.replace(" ", "")))).rowcount == 1

def mail_setup(c, uid, d):
    password_ok(c, uid, d)
    send_code(c, uid)

def mail_enable(c, uid, d):
    if not mail_check(c, uid, app.text(d, "code", 6, 10)): raise app.Err("wrong_code")
    c.execute("UPDATE email_otp SET enabled=1 WHERE user_id=?", (uid,))
    features.log(c, uid, "email_otp_enabled")

def mail_disable(c, uid, d):
    password_ok(c, uid, d)
    c.execute("DELETE FROM email_otp WHERE user_id=?", (uid,))
    features.log(c, uid, "email_otp_disabled")

def remove(c, uid):
    c.execute("DELETE FROM recovery WHERE user_id=?", (uid,))
    c.execute("DELETE FROM totp WHERE user_id=?", (uid,))

def disable(c, uid, d):
    password_ok(c, uid, d)
    if not enabled(c, uid) or not check(c, uid, app.text(d, "code", 6, 20)): raise app.Err("wrong_code")
    remove(c, uid)
    features.log(c, uid, "mfa_disabled")

ACTIONS = {"mfa_setup": setup, "mfa_enable": enable, "mfa_disable": disable,
           "mail_setup": mail_setup, "mail_enable": mail_enable, "mail_disable": mail_disable}
