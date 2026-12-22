"""Hardening: security headers, rate limits, password policy, security events and session control."""
import base64, ipaddress, os, re, threading, time
from collections import defaultdict, deque
import app, features

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob: https:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'; frame-src https://www.youtube-nocookie.com https://www.tiktok.com")
HEADERS = {
    "Content-Security-Policy": CSP,
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(self), microphone=(self), geolocation=(), payment=(), usb=(), fullscreen=(self \"https://www.youtube-nocookie.com\" \"https://www.tiktok.com\"), autoplay=(self \"https://www.youtube-nocookie.com\" \"https://www.tiktok.com\"), picture-in-picture=(self \"https://www.youtube-nocookie.com\"), encrypted-media=(self \"https://www.youtube-nocookie.com\")",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
HSTS = "max-age=31536000; includeSubDomains"  # sent when TP_SECURE is set (HTTPS)

COMMON = set("""password password1 password12 password123 passw0rd123 qwertyuiop qwerty123 qwertyuiop1 1234567890 12345678910 0123456789
iloveyou123 admin12345 administrator welcome123 letmein123 timorpay123 timorleste123 dilitimor123 abc1234567 1q2w3e4r5t 1qaz2wsx3edc
changeme123 trustno1234 monkey12345 football123 baseball123 superman123 123456789a a123456789 aaaaaaaaaa 1111111111 0000000000""".split())

def check_password(pw, email="", name=""):
    low = pw.lower()
    local = email.split("@")[0].lower()
    if low in COMMON or len(set(pw)) < 5 or low.isdigit() and len(set(pw)) < 7: raise app.Err("weak_password")
    if len(local) >= 4 and local in low: raise app.Err("weak_password")
    if len(name.strip()) >= 4 and name.strip().lower().replace(" ", "") in low.replace(" ", ""): raise app.Err("weak_password")

# ---------- rate limit (per client IP, sliding window, in memory) ----------
LIMITS = {"auth": (12, 60), "api": (300, 60), "usr": (240, 60), "money": (20, 60)}  # per IP; "usr" per logged-in user; "money" for sending money
_hits, _lock = defaultdict(deque), threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS ipbans(ip TEXT PRIMARY KEY, until REAL NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, severity TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL, seen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS freezes(user_id INTEGER PRIMARY KEY REFERENCES users(id), since REAL NOT NULL);
"""

def _valid(ip):
    try: return ipaddress.ip_address(ip)
    except ValueError: return None

def client_ip(h):
    """The real visitor address. Cloudflare's header cannot be forged past Render's edge; otherwise walk X-Forwarded-For from the
    right and take the first public address (the part a visitor writes himself is on the left, so it is never trusted)."""
    cf = _valid((h.headers.get("CF-Connecting-IP") or "").strip())
    if cf: return str(cf)
    for part in reversed((h.headers.get("X-Forwarded-For") or "").split(",")):
        a = _valid(part.strip())
        if a and a.is_global: return str(a)
    return h.client_address[0][:64]

def secure():
    """HTTPS mode (Secure cookies + HSTS): on when TP_SECURE is set, and automatically on Render's https address."""
    return bool(os.environ.get("TP_SECURE")) or os.environ.get("RENDER_EXTERNAL_URL", "").startswith("https://")

def admin_ip_ok(ip):
    """Optional ADMIN_IPS (comma separated): when set, the admin account works only from those addresses. Remove the variable to unlock."""
    allowed = [a.strip() for a in os.environ.get("ADMIN_IPS", "").split(",") if a.strip()]
    return not allowed or ip in allowed

def step_up(c, uid, d):
    """Re-check the password (and the 2FA code when 2FA is on) before a sensitive admin action. Five wrong tries in 10 minutes lock it."""
    import mfa
    now = time.time()
    bad = c.execute("SELECT COUNT(*) FROM audit WHERE actor=? AND action='stepup_fail' AND created>?", (uid, now - 600)).fetchone()[0]
    if bad >= 5: raise app.Err("locked", 429)
    salt, h = c.execute("SELECT salt,hash FROM users WHERE id=?", (uid,)).fetchone()
    pw = d.get("password")
    ok = isinstance(pw, str) and 0 < len(pw) <= 128 and app.hmac.compare_digest(app.pw_hash(pw, salt), h)
    if ok and mfa.enabled(c, uid):
        otp = d.get("otp")
        if not isinstance(otp, str) or not otp.strip(): raise app.Err("otp_required", 401)
        ok = len(otp) <= 20 and mfa.check(c, uid, otp)
    if not ok:
        features.log(c, uid, "stepup_fail", "")
        if bad + 1 >= 3: alert(c, "stepup_fail", "critical", f"Repeated wrong password/2FA for a sensitive admin action (user {uid}). The session may be stolen.")
        raise app.Err("bad_password", 403)

def is_public(ip):
    a = _valid(ip); return bool(a and a.is_global)

# ---------- active defence: probes, repeated failures, bans ----------
PROBES = ("/.env", "/.git", "/wp-login", "/wp-admin", "/xmlrpc.php", "/phpmyadmin", "/admin.php", "/cgi-bin", "/vendor/phpunit", "/shell", "/actuator", "/config.json", "/.aws", "/server-status", "/etc/passwd", "/boaform")
FAIL_LIMIT, FAIL_WINDOW, BAN_FAILS, BAN_PROBE = 10, 600, 3600, 86400
_fails = defaultdict(deque)

def banned(c, ip):
    r = c.execute("SELECT until FROM ipbans WHERE ip=?", (ip,)).fetchone()
    return bool(r and r[0] > time.time())

def ban(c, ip, seconds, reason):
    if not is_public(ip): return False  # never ban a private/proxy address: that could lock out everybody
    until = time.time() + seconds
    c.execute("INSERT INTO ipbans(ip,until,reason,created) VALUES(?,?,?,?) ON CONFLICT(ip) DO UPDATE SET until=excluded.until, reason=excluded.reason", (ip, until, reason, time.time()))
    features.log(c, None, "ip_banned", f"{ip} | {reason}")
    alert(c, "ip_banned", "warn", f"{ip} | {reason}")
    return True

def is_probe(path):
    p = path.split("?")[0].lower()
    return any(x in p for x in PROBES)

def note_fail(c, ip, now=None):
    """Too many failed logins from one address (any accounts) = password guessing; ban it for an hour. Counted from the audit table, so it survives restarts."""
    now = now or time.time(); prefix = ip + " | "
    n = c.execute("SELECT COUNT(*) FROM audit WHERE action='login_fail' AND created>? AND substr(detail,1,?)=?", (now - FAIL_WINDOW, len(prefix), prefix)).fetchone()[0]
    if n >= FAIL_LIMIT: return ban(c, ip, BAN_FAILS, f"{FAIL_LIMIT} failed logins in {FAIL_WINDOW // 60} min")
    return False

def guard(c, h):
    """Run first on every request. Returns an error code when the visitor must be turned away."""
    ip = client_ip(h)
    if is_probe(h.path):
        features.log(c, None, "attack_probe", f"{ip} | {h.path[:80]}"); ban(c, ip, BAN_PROBE, "probe " + h.path[:40]); return "blocked"
    if banned(c, ip): return "blocked"
    return None

def allow(ip, bucket, now=None):
    n, win = LIMITS[bucket]; now = now or time.time()
    with _lock:
        if len(_hits) > 20000: _hits.clear()
        q = _hits[(ip, bucket)]
        while q and q[0] <= now - win: q.popleft()
        if len(q) >= n: return False
        q.append(now); return True

def same_origin(h):
    from urllib.parse import urlparse
    o = h.headers.get("Origin")
    return not o or urlparse(o).netloc == h.headers.get("Host", "")

# ---------- security events / sessions ----------
EVENTS = ("account_frozen", "account_unfrozen", "login_ok", "new_device", "login_fail", "login_locked", "password_changed", "logout_all", "mfa_enabled", "mfa_disabled", "email_otp_enabled", "email_otp_disabled")
MAX_SESSIONS = 5

def event(c, uid, action, h):
    ip = client_ip(h)
    features.log(c, uid, action, f"{ip} | {(h.headers.get('User-Agent') or '')[:80]}")
    if action == "login_fail": note_fail(c, ip)
    if uid and action == "login_ok": _new_device(c, uid, ip, (h.headers.get("User-Agent") or "")[:80])
    if uid and action in ("login_fail", "login_locked", "login_ok", "account_frozen"):
        em = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
        if em and features.is_admin(em[0]):
            if action == "login_ok":
                known = [r[0].split(" | ")[0] for r in c.execute("SELECT detail FROM audit WHERE actor=? AND action='login_ok' ORDER BY id DESC LIMIT 11 OFFSET 1", (uid,)).fetchall()]
                if known and ip not in known: alert(c, "admin_new_ip", "warn", f"Admin login from a new address: {ip}")
            elif action in ("login_fail", "login_locked"): alert(c, "admin_attack", "critical", f"Someone is trying to enter the ADMIN account from {ip}")
        if action == "account_frozen": alert(c, "account_frozen", "warn", f"A user froze their account (possible hack): user {uid}")

def _new_device(c, uid, ip, ua):
    """A login from a browser/phone never seen before on this account: tell the owner by e-mail, so a stolen password is noticed."""
    old = [r[0].split(" | ", 1)[1] if " | " in r[0] else "" for r in c.execute("SELECT detail FROM audit WHERE actor=? AND action='login_ok' ORDER BY id DESC LIMIT 30 OFFSET 1", (uid,)).fetchall()]
    if not old or ua in old: return  # the first login ever is not "new"
    features.log(c, uid, "new_device", f"{ip} | {ua}")
    import mailer
    to = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]
    if not mailer.configured(): return
    def go():
        try: mailer.send(to, "TIMOR PAY: login husi dispozitivu foun / new device login", f"Iha login ba ita-nia konta husi dispozitivu foun (IP {ip}).\nSe la'ós ita, troka password no tuir 'Sai husi dispozitivu hotu' iha Seguransa, ka konjela konta.\n\nThere was a login to your account from a new device (IP {ip}). If it was not you, change your password, use 'Log out everywhere' in Security, or freeze the account.")
        except app.Err: pass
    threading.Thread(target=go, daemon=True).start()

def trim_sessions(c, uid):
    rows = c.execute("SELECT token FROM sessions WHERE user_id=? ORDER BY expires DESC", (uid,)).fetchall()
    for (t,) in rows[MAX_SESSIONS:]: c.execute("DELETE FROM sessions WHERE token=?", (t,))

def sec_events(c, uid, d):
    q = ",".join("?" * len(EVENTS))
    rows = c.execute(f"SELECT action,detail,created FROM audit WHERE actor=? AND action IN ({q}) ORDER BY id DESC LIMIT 15", (uid, *EVENTS)).fetchall()
    return [{"action": r[0], "detail": r[1], "time": r[2]} for r in rows]

def sec_status(c, uid, d):
    import mfa
    email = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]
    return {"frozen": bool(c.execute("SELECT 1 FROM freezes WHERE user_id=?", (uid,)).fetchone()),
            "sessions": c.execute("SELECT COUNT(*) FROM sessions WHERE user_id=? AND expires>?", (uid, time.time())).fetchone()[0],
            "mfa": bool(mfa.enabled(c, uid) or mfa.mail_on(c, uid)), "admin": features.is_admin(email)}

def sec_logout_all(c, uid, d):
    c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    features.log(c, uid, "logout_all", "")
    return None

def sec_freeze(c, uid, d):
    """Panic button: nothing can leave the account (transfers, purchases, trades) until the owner unfreezes it with the password."""
    c.execute("INSERT INTO freezes(user_id,since) VALUES(?,?) ON CONFLICT(user_id) DO NOTHING", (uid, time.time()))
    c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))  # a thief who is already logged in is thrown out
    features.log(c, uid, "account_frozen", "")

def sec_unfreeze(c, uid, d):
    salt, h = c.execute("SELECT salt,hash FROM users WHERE id=?", (uid,)).fetchone()
    if not app.hmac.compare_digest(app.pw_hash(app.text(d, "password", 1, 128), salt), h): raise app.Err("bad_password", 403)
    c.execute("DELETE FROM freezes WHERE user_id=?", (uid,)); features.log(c, uid, "account_unfrozen", "")

def _admin_only(c, uid):
    email = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]
    if not features.is_admin(email): raise app.Err("forbidden", 403)

def sec_defense(c, uid, d):
    _admin_only(c, uid)
    bans = c.execute("SELECT ip,until,reason FROM ipbans WHERE until>? ORDER BY created DESC LIMIT 50", (time.time(),)).fetchall()
    ev = c.execute("SELECT action,detail,created FROM audit WHERE action IN ('attack_probe','ip_banned') ORDER BY id DESC LIMIT 30").fetchall()
    return {"bans": [{"ip": b[0], "until": b[1], "reason": b[2]} for b in bans], "events": [{"action": e[0], "detail": e[1], "time": e[2]} for e in ev]}

def sec_unban(c, uid, d):
    _admin_only(c, uid); c.execute("DELETE FROM ipbans WHERE ip=?", (app.text(d, "ip", 3, 64),))




# ---------- alerts to the admin (in the app, and by e-mail when Brevo is configured) ----------
_mailed, _mail_lock = {}, threading.Lock()

def _mail_admin(kind, severity, detail):
    import mailer
    to = (os.environ.get("ADMIN_EMAIL") or "").strip()
    if not (to and mailer.configured()): return
    now = time.time()
    with _mail_lock:
        if now - _mailed.get(kind, 0) < 600 or sum(1 for t in _mailed.values() if now - t < 3600) >= 20: return  # at most 1 mail per kind per 10 min
        _mailed[kind] = now
    def go():
        try: mailer.send(to, f"[{severity.upper()}] TIMOR PAY: {kind}", f"{detail}\n\nHare iha app: Admin > Defeza. / See the app: Admin > Defence.")
        except app.Err: pass
    threading.Thread(target=go, daemon=True).start()

def alert(c, kind, severity, detail):
    """Record a security alert (same kind+detail is stored once per 10 minutes) and tell the admin."""
    detail = detail[:300]
    if c.execute("SELECT 1 FROM alerts WHERE kind=? AND detail=? AND created>?", (kind, detail, time.time() - 600)).fetchone(): return
    c.execute("INSERT INTO alerts(severity,kind,detail,created) VALUES(?,?,?,?)", (severity, kind, detail, time.time()))
    if severity in ("warn", "critical"): _mail_admin(kind, severity, detail)

def sec_alerts(c, uid, d):
    _admin_only(c, uid)
    rows = c.execute("SELECT severity,kind,detail,created,seen FROM alerts ORDER BY id DESC LIMIT 30").fetchall()
    day = time.time() - 86400
    n = lambda q, *a: c.execute(q, a).fetchone()[0]
    return {"alerts": [dict(zip(("severity", "kind", "detail", "time", "seen"), r)) for r in rows], "unseen": n("SELECT COUNT(*) FROM alerts WHERE seen=0"),
            "day": {"probes": n("SELECT COUNT(*) FROM audit WHERE action='attack_probe' AND created>?", day), "bans": n("SELECT COUNT(*) FROM audit WHERE action='ip_banned' AND created>?", day),
                    "failed": n("SELECT COUNT(*) FROM audit WHERE action='login_fail' AND created>?", day), "flagged": n("SELECT COUNT(*) FROM alerts WHERE kind='content_blocked' AND created>?", day)},
            "mail": __import__("mailer").configured()}

def sec_alerts_seen(c, uid, d):
    _admin_only(c, uid); c.execute("UPDATE alerts SET seen=1 WHERE seen=0")

# ---------- phishing / malware filters ----------
BLOCK = re.compile(r"javascript:|vbscript:|data:text/html|<\s*script|<\s*iframe|onerror\s*=|onload\s*=|\.(?:apk|exe|scr|bat|msi|jar|ps1|vbs|dmg)(?:\?|\s|$)", re.I)
CREDS = re.compile(r"(?:otp|kodigu|kode|code|codigo|código|password|liafuan[- ]?pase|kata sandi|senha|seed phrase|private key|cvv|\bpin\b)", re.I)
ASK = re.compile(r"(?:send|give|share|haruka|fo mai|fó mai|kirim|beri|bagi|enviar|envie|partilh|tell me|hatudu|hakerek mai|need your|presiza|mau|minta)", re.I)
SHORT = re.compile(r"(?:bit\.ly|tinyurl|t\.co/|cutt\.ly|is\.gd|rb\.gy|shorturl|goo\.gl|ow\.ly|wa\.me/\+?\d+\?text)", re.I)
RAWIP = re.compile(r"https?://\d{1,3}(?:\.\d{1,3}){3}|xn--|https?://[^\s/]*@", re.I)

def scan(c, uid, text, where):
    """Blocks code/malware links and requests for codes or passwords; only warns the admin about odd links (short links, raw IPs)."""
    if not isinstance(text, str) or not text: return
    if BLOCK.search(text) or (CREDS.search(text) and ASK.search(text) and len(text) < 400):
        alert(c, "content_blocked", "warn", f"user {uid} in {where}: {text[:120]!r}")
        raise app.Err("unsafe_content", 422)
    if SHORT.search(text) or RAWIP.search(text):
        alert(c, "content_link", "info", f"user {uid} in {where}: {text[:120]!r}")

def check_jpeg_bytes(raw):
    """A real JPEG and nothing else: no data after the end marker, no script or PHP hidden inside."""
    low = raw.lower()
    return raw[:3] == b"\xff\xd8\xff" and raw[-2:] == b"\xff\xd9" and not any(x in low for x in (b"<script", b"<?php", b"<html", b"javascript:", b"mz\x90\x00"))

def check_jpeg_data_url(v):
    try: raw = base64.b64decode(v.split(",", 1)[1], validate=True)
    except Exception: return False
    return check_jpeg_bytes(raw)

# ---------- 24h watchdog ----------
def check_once(c):
    """One round of self-checks: money must always balance; a wave of failed logins is an attack in progress."""
    if c.execute("SELECT COALESCE(SUM(cents),0) FROM entries").fetchone()[0] != 0: alert(c, "ledger_imbalance", "critical", "The ledger does not balance! Stop and check the database.")
    n = c.execute("SELECT COUNT(*) FROM audit WHERE action='login_fail' AND created>?", (time.time() - 300,)).fetchone()[0]
    if n >= 30: alert(c, "attack_wave", "warn", f"{n} failed logins in the last 5 minutes (password guessing attack)")
    burst(c)
    if os.environ.get("ADMIN_EMAIL") and not c.execute("SELECT 1 FROM alerts WHERE kind='setup' AND created>?", (time.time() - 86400,)).fetchone():  # once a day
        bad = [i["id"] for i in checklist(c) if not i["ok"] and i["id"] in ("https", "kyc_secret", "admin_2fa", "database", "admin_env")]
        if bad: alert(c, "setup", "warn", "Security setup missing: " + ", ".join(bad) + " (Admin page, AI Control, Checklist)")
    try: __import__("ai_control").auto_defense(c)  # automatic defence, only when the admin switched it on
    except Exception as e: print("AI defense error:", type(e).__name__)

BURST_CENTS, BURST_WINDOW = 30_000, 600  # USD 300 leaving one account in 10 minutes (the daily limit is USD 500)

def burst(c):
    """Money leaving one ordinary account unusually fast: warn the admin (who, or the AI Control, can freeze it)."""
    rows = c.execute("SELECT e.account, SUM(-e.cents) FROM entries e JOIN txns t ON t.id=e.txn_id WHERE t.created>? AND e.cents<0 AND e.currency='USD' AND substr(e.account,1,5)='user:' "
                     "GROUP BY e.account HAVING SUM(-e.cents)>=?", (time.time() - BURST_WINDOW, BURST_CENTS)).fetchall()
    for acct, total in rows:
        r = c.execute("SELECT email FROM users WHERE id=?", (int(acct[5:]),)).fetchone()
        if r and not features.is_admin(r[0]): alert(c, "money_burst", "warn", f"{r[0]} sent out USD {int(total) / 100:.2f} in {BURST_WINDOW // 60} minutes")

def watchdog(interval=60):
    while True:
        try:
            c = app.connect()
            try: check_once(c)
            finally: c.close()
        except Exception as e: print("Watchdog error:", type(e).__name__)
        time.sleep(interval)

def checklist(c):
    """Setup problems the admin can fix. ok=False means attention."""
    import mailer, mfa
    admin = c.execute("SELECT id,email FROM users").fetchall()
    aid = next((r[0] for r in admin if features.is_admin(r[1])), None)
    e = os.environ.get
    return [{"id": "https", "ok": secure()}, {"id": "kyc_secret", "ok": len(e("KYC_SECRET", "")) >= 16}, {"id": "admin_2fa", "ok": bool(aid and mfa.enabled(c, aid))},
            {"id": "mail_alerts", "ok": bool(mailer.configured())}, {"id": "database", "ok": bool(e("DATABASE_URL"))}, {"id": "admin_env", "ok": bool(e("ADMIN_EMAIL")) and len(e("ADMIN_PASSWORD", "x" * 12)) >= 12},
            {"id": "ai_key", "ok": bool(e("GEMINI_API_KEY"))}, {"id": "email_verify", "ok": __import__("emailver").required()}, {"id": "admin_ips", "ok": bool(e("ADMIN_IPS", "").strip())}]

def sec_checklist(c, uid, d):
    _admin_only(c, uid); return checklist(c)

def backup_json(c):
    """Admin download: the ledger and security tables for an offline copy. Never passwords, sessions, 2FA secrets or ID photos."""
    import json
    out = {"exported": time.time(), "note": "SANDBOX backup. No passwords, sessions, 2FA or ID files."}
    q = {"users": "SELECT id,name,email FROM users", "txns": "SELECT * FROM txns ORDER BY id", "entries": "SELECT * FROM entries ORDER BY id", "freezes": "SELECT * FROM freezes",
         "reversals": "SELECT * FROM reversals", "audit": "SELECT * FROM audit ORDER BY id DESC LIMIT 20000"}
    for k, sql in q.items():
        cur = c.execute(sql); cols = [d[0] for d in cur.description]
        out[k] = [dict(zip(cols, r)) for r in cur.fetchall()]
    return json.dumps(out, default=str).encode()

ACTIONS = {f.__name__: f for f in (sec_checklist, sec_events, sec_status, sec_logout_all, sec_freeze, sec_unfreeze, sec_defense, sec_unban, sec_alerts, sec_alerts_seen)}


# ---------- keep the free server awake ----------
def ping_once(url):
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + "/health", headers={"User-Agent": "TimorPay-keepalive"}), timeout=20) as r: return r.status == 200
    except Exception: return False

def keepalive(url, interval=600):
    """Render's free plan sleeps after 15 minutes without traffic. A request to our own public address every 10 minutes counts as traffic."""
    while True:
        time.sleep(interval)
        ping_once(url)
