"""TIMOR PAY - foundation (Phase 1 + part of Phase 2). Development use only."""
import hashlib, hmac, json, os, re, secrets, sqlite3, sys, threading, time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import db

DB = os.environ.get("TP_DB", "timorpay.db")
CURRENCIES = ("USD", "EUR", "GBP", "AUD", "IDR", "SGD", "MYR", "PHP", "CNY", "JPY", "BRL")  # non-USD need live rates (money.py)
MAX_CENTS = 100_000_00

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  salt BLOB NOT NULL, hash BLOB NOT NULL, fails INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS txns(id INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, actor INTEGER, idem TEXT NOT NULL,
  request TEXT NOT NULL, note TEXT NOT NULL, created REAL NOT NULL, UNIQUE(actor, idem));
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, txn_id INTEGER NOT NULL REFERENCES txns(id),
  account TEXT NOT NULL, currency TEXT NOT NULL, cents INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS entries_account ON entries(account, currency);
CREATE TRIGGER IF NOT EXISTS no_upd_e BEFORE UPDATE ON entries BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_del_e BEFORE DELETE ON entries BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_upd_t BEFORE UPDATE ON txns BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_del_t BEFORE DELETE ON txns BEGIN SELECT RAISE(ABORT,'immutable'); END;
"""

class Err(Exception):
    def __init__(self, code, status=400): self.code, self.status = code, status

def connect():
    import features, extras, market, ai, mfa, money, invest, derivs
    return db.connect(DB, SCHEMA + features.SCHEMA + extras.SCHEMA + market.SCHEMA + ai.SCHEMA + mfa.SCHEMA + money.SCHEMA + invest.SCHEMA + derivs.SCHEMA + __import__('security').SCHEMA + __import__('idcheck').SCHEMA + __import__('timorcoins').SCHEMA + __import__('sporders').SCHEMA + __import__('clocal').SCHEMA + __import__('games').SCHEMA + __import__('gridbot').SCHEMA + __import__('reversal').SCHEMA + __import__('ai_control').SCHEMA + __import__('emailver').SCHEMA + __import__('videos').SCHEMA + __import__('sponsor').SCHEMA +
        "CREATE UNIQUE INDEX IF NOT EXISTS one_payment ON txns(idem) WHERE idem LIKE 'request:%';")

def pw_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)

def text(d, key, low=1, high=100):
    v = d.get(key)
    if not isinstance(v, str) or not low <= len(v.strip()) <= high: raise Err("invalid_" + key)
    return v.strip()

def register(c, d):
    email, name, pw = text(d, "email", 5).lower(), text(d, "name", 2), text(d, "password", 10, 128)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email): raise Err("invalid_email")
    import security; security.check_password(pw, email, name)
    salt = secrets.token_bytes(16)
    try:
        c.execute("INSERT INTO users(email,name,salt,hash) VALUES(?,?,?,?)", (email, name, salt, pw_hash(pw, salt)))
    except db.IntegrityError:
        raise Err("email_in_use")

def login(c, d):
    email, pw = text(d, "email").lower(), text(d, "password", 1, 128)
    row = c.execute("SELECT id,salt,hash,locked_until FROM users WHERE email=?", (email,)).fetchone()
    if not row:
        pw_hash(pw, b"\0" * 16)  # same work as a real login, so timing does not reveal which emails exist
        raise Err("bad_login", 401)
    uid, salt, h, locked = row
    if locked > time.time(): raise Err("locked", 429)
    import mfa
    ok = hmac.compare_digest(pw_hash(pw, salt), h)
    if ok and mfa.enabled(c, uid):
        otp = d.get("otp")
        if not isinstance(otp, str) or not otp.strip(): raise Err("otp_required", 401)
        ok = len(otp) <= 20 and mfa.check(c, uid, otp)
    elif ok and mfa.mail_on(c, uid):
        otp = d.get("otp")
        if not isinstance(otp, str) or not otp.strip():
            mfa.send_code(c, uid)
            raise Err("otp_sent", 401)
        ok = len(otp) <= 20 and mfa.mail_check(c, uid, otp)
    if not ok:  # wrong codes count towards the lockout, like wrong passwords
        c.execute("UPDATE users SET fails=fails+1, locked_until=CASE WHEN fails>=4 THEN ? ELSE 0 END WHERE id=?",
                  (time.time() + 900, uid))
        raise Err("bad_login", 401)
    import emailver
    if emailver.unverified(c, uid): raise Err("email_unverified", 403)  # password was right, but the e-mail address is not confirmed yet
    c.execute("UPDATE users SET fails=0, locked_until=0 WHERE id=?", (uid,))
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES(?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), uid, time.time() + 3600))
    return token

def balance(c, account, currency):
    return c.execute("SELECT COALESCE(SUM(cents),0) FROM entries WHERE account=? AND currency=?",
                     (account, currency)).fetchone()[0]

def post(c, actor, idem, source, dest, currency, cents, note, allow_negative=False, check=None, legs=(), after=None):
    """Atomic, balanced, idempotent ledger posting. Extra legs: (source, dest, currency, cents)."""
    legs = [tuple(x) for x in legs]
    request = json.dumps([source, dest, currency, cents, note] + ([legs] if legs else []))
    c.execute("BEGIN IMMEDIATE")
    try:
        old = c.execute("SELECT ref,request FROM txns WHERE COALESCE(actor,0)=? AND idem=?", (actor or 0, idem)).fetchone()
        if old:
            if old[1] != request: raise Err("idempotency_conflict", 409)
            c.execute("COMMIT")
            return old[0]
        if actor and source == f"user:{actor}" and c.execute("SELECT 1 FROM freezes WHERE user_id=?", (actor,)).fetchone(): raise Err("account_frozen", 403)
        if actor and source == f"user:{actor}" and __import__("ai_control").locked_down(c) and not __import__("features").is_admin(c.execute("SELECT email FROM users WHERE id=?", (actor,)).fetchone()[0]): raise Err("lockdown", 503)
        if check: check()  # limits are checked while the ledger is locked
        allv = [(source, dest, currency, cents)] + legs
        need = {}
        for s, d, cur, amt in allv:
            if type(amt) is not int or amt <= 0: raise Err("invalid_amount")
            need[(s, cur)] = need.get((s, cur), 0) + amt
        for (s, cur), amt in need.items():
            if s.startswith("system:") and (s, cur) != (source, currency): continue
            if not allow_negative and balance(c, s, cur) < amt: raise Err("insufficient_funds")
        ref = "TP-" + secrets.token_hex(8).upper()
        tid = c.execute("INSERT INTO txns(ref,actor,idem,request,note,created) VALUES(?,?,?,?,?,?) RETURNING id",
                        (ref, actor, idem, request, note, time.time())).fetchone()[0]
        rows = []
        for s, d, cur, amt in allv: rows += [(tid, s, cur, -amt), (tid, d, cur, amt)]
        c.executemany("INSERT INTO entries(txn_id,account,currency,cents) VALUES(?,?,?,?)", rows)
        if after: after(tid)
        c.execute("COMMIT")
        return ref
    except BaseException:
        c.execute("ROLLBACK")
        raise

def transfer(c, uid, d):
    to = text(d, "to").lower()
    idem = text(d, "key", 8, 64)
    if idem.startswith("request:"): raise Err("invalid_key")
    note = d.get("note", "")
    if not isinstance(note, str) or len(note) > 140: raise Err("invalid_note")
    import security; security.scan(c, uid, note, "transfer note")
    cents, currency = d.get("cents"), d.get("currency")
    if currency not in CURRENCIES: raise Err("currency_unavailable")
    if type(cents) is not int or not 0 < cents <= (MAX_CENTS if currency == "USD" else 10**12): raise Err("invalid_amount")
    row = c.execute("SELECT id FROM users WHERE email=?", (to,)).fetchone()
    if not row or row[0] == uid: raise Err("invalid_recipient")
    import features, money
    fs = money.fee_split(c, uid, cents, "transfer", currency)  # sender pays amount + fee; recipient gets the full amount
    return post(c, uid, idem, f"user:{uid}", f"user:{row[0]}", currency, cents, note,
                check=lambda: features.check_transfer(c, uid, cents + fs["fee"], currency), legs=fs["legs"], after=fs["after"])

def history(c, uid, limit=50):
    rows = c.execute("""SELECT t.ref,t.created,t.note,e.currency,e.cents FROM entries e JOIN txns t ON t.id=e.txn_id
                        WHERE e.account=? ORDER BY e.id DESC LIMIT ?""", (f"user:{uid}", limit))
    return [dict(zip(("ref", "created", "note", "currency", "cents"), r)) for r in rows]

class Server(ThreadingHTTPServer):
    """Caps simultaneous connections (a flood cannot exhaust the free server) and idle sockets time out (Handler.timeout)."""
    request_queue_size = 128
    _slots = threading.BoundedSemaphore(int(os.environ.get("MAX_CONN", "120")))
    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False): return self.shutdown_request(request)
        super().process_request(request, client_address)
    def process_request_thread(self, request, client_address):
        try: super().process_request_thread(request, client_address)
        finally: self._slots.release()

class Handler(BaseHTTPRequestHandler):
    timeout = 20
    def send(self, status, body, ctype="application/json", cookie=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        import security
        for k, v in security.HEADERS.items(): self.send_header(k, v)
        if security.secure(): self.send_header("Strict-Transport-Security", security.HSTS)
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def token_hash(self):
        m = SimpleCookie(self.headers.get("Cookie", "")).get("tp")
        return hashlib.sha256(m.value.encode()).hexdigest() if m else ""

    def user(self, c):
        row = c.execute("SELECT u.id,u.name,u.email FROM sessions s JOIN users u ON u.id=s.user_id "
                        "WHERE s.token=? AND s.expires>?", (self.token_hash(), time.time())).fetchone()
        if not row: raise Err("unauthorized", 401)
        import features, security
        if os.environ.get("ADMIN_IPS") and features.is_admin(row[2]) and not security.admin_ip_ok(security.client_ip(self)): raise Err("admin_ip_blocked", 403)
        return row

    def handle_api(self, method):
        import features, extras, market, ai, mfa, money, invest, derivs, security, idcheck, timorcoins, sporders, clocal, games, gridbot, reversal, ai_control, videos, sponsor
        c = connect()
        try:
            blocked = security.guard(c, self)
            if blocked: raise Err(blocked, 403)
            bucket = "auth" if self.path in ("/api/v1/login", "/api/v1/register", "/api/v1/password", "/api/v1/verify_email", "/api/v1/resend_code") else "api"
            if not security.allow(security.client_ip(self), bucket): raise Err("rate_limited", 429)
            if method == "POST" and not security.same_origin(self): raise Err("forbidden", 403)
            if method == "GET" and self.path == "/api/v1/me":
                uid, name, email = self.user(c)
                ice = [{"urls": "stun:stun.l.google.com:19302"}]
                if os.environ.get("TURN_URL"):  # optional relay for mobile networks
                    ice.append({"urls": os.environ["TURN_URL"], "username": os.environ.get("TURN_USER", ""),
                                "credential": os.environ.get("TURN_PASS", "")})
                return self.send(200, {"version": "5.5", "mfa": mfa.enabled(c, uid), "mailotp": mfa.mail_on(c, uid), "role": market.role_of(c, uid), "ice": ice, "name": name, "email": email, "history": history(c, uid),
                                       "profile": features.profile(c, uid), "admin": features.is_admin(email), "tickets": extras.tickets(c, uid),
                                       "balances": {x: balance(c, f"user:{uid}", x) for x in CURRENCIES}})
            if method == "GET" and self.path == "/api/v1/statement":
                return self.send(200, features.statement_csv(c, self.user(c)[0]), "text/csv; charset=utf-8")
            if method == "GET" and self.path.startswith("/api/v1/admin/idimg?"):
                from urllib.parse import urlparse, parse_qs
                uid, _, email = self.user(c)
                if not features.is_admin(email): raise Err("forbidden", 403)
                q = parse_qs(urlparse(self.path).query)
                try: cid = int(q.get("c", [""])[0])
                except ValueError: raise Err("not_found", 404)
                return self.send(200, idcheck.image(c, uid, cid, q.get("s", [""])[0]), "image/jpeg")
            if method == "GET" and self.path == "/api/v1/admin/kyc":
                if not features.is_admin(self.user(c)[2]): raise Err("forbidden", 403)
                return self.send(200, features.pending(c))
            if method == "GET" and self.path == "/api/v1/admin/tickets":
                if not features.is_admin(self.user(c)[2]): raise Err("forbidden", 403)
                return self.send(200, extras.tickets(c))
            if method == "GET" and self.path == "/api/v1/admin/backup":
                if not features.is_admin(self.user(c)[2]): raise Err("forbidden", 403)
                features.log(c, self.user(c)[0], "backup_export")
                return self.send(200, security.backup_json(c), "application/json; charset=utf-8")
            if method == "GET" and self.path == "/api/v1/admin/report":
                if not features.is_admin(self.user(c)[2]): raise Err("forbidden", 403)
                return self.send(200, features.report_csv(c), "text/csv; charset=utf-8")
            if method == "GET" and self.path == "/api/v1/admin/users":
                uid, _, email = self.user(c)
                if not features.is_admin(email): raise Err("forbidden", 403)
                return self.send(200, features.users(c, uid))
            if method != "POST": raise Err("not_found", 404)
            if self.headers.get("Content-Type") != "application/json": raise Err("json_required", 415)
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= {"/api/v1/s/sell": 200_000, "/api/v1/s/send": 30_000, "/api/v1/s/ask": 8_000, "/api/v1/s/pm_save": 200_000, "/api/v1/s/pm_order": 200_000, "/api/v1/s/id_submit": 2_400_000}.get(self.path, 4096): raise Err("too_large", 413)
            d = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(d, dict): raise Err("invalid_json")
            flags = "HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if security.secure() else "")
            if self.path == "/api/v1/register":
                if d.get("role") not in market.ROLES: raise Err("invalid_role")
                import emailver
                emailver.pre_register(c, d)
                inviter = money.find_inviter(c, d.get("invite"))
                register(c, d)
                new_id = c.execute("SELECT id FROM users WHERE email=?", (d["email"].strip().lower(),)).fetchone()[0]
                market.set_role(c, new_id, d)
                if inviter: c.execute("INSERT INTO referrals(user_id,inviter) VALUES(?,?)", (new_id, inviter))
                if emailver.required(): return self.send(201, {"ok": True, "verify": True, "sent": emailver.start(c, new_id, d["email"].strip().lower())})
                return self.send(201, {"ok": True})
            if self.path == "/api/v1/verify_email":
                import emailver; emailver.verify(c, d); return self.send(200, {"ok": True})
            if self.path == "/api/v1/resend_code":
                import emailver; emailver.resend(c, d); return self.send(200, {"ok": True})
            if self.path == "/api/v1/login":
                try: token = login(c, d)
                except Err as e:
                    row = c.execute("SELECT id FROM users WHERE email=?", (str(d.get("email", "")).strip().lower(),)).fetchone()
                    if row and e.code in ("bad_login", "locked"): security.event(c, row[0], "login_locked" if e.code == "locked" else "login_fail", self)
                    raise
                uid = c.execute("SELECT user_id FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()[0]
                security.trim_sessions(c, uid); security.event(c, uid, "login_ok", self)
                return self.send(200, {"ok": True}, cookie=f"tp={token}; {flags}")
            if self.path == "/api/v1/logout":
                c.execute("DELETE FROM sessions WHERE token=?", (self.token_hash(),))
                return self.send(200, {"ok": True}, cookie=f"tp=; Max-Age=0; {flags}")
            if self.path == "/api/v1/transfers":
                if not security.allow(f"u{self.user(c)[0]}", "money"): raise Err("rate_limited", 429)
                return self.send(201, {"ref": transfer(c, self.user(c)[0], d)})
            if self.path.startswith("/api/v1/s/"):
                uid = self.user(c)[0]
                name = self.path[len("/api/v1/s/"):]
                if not security.allow(f"u{uid}", "usr") or (name in ("coin_send", "gm_sell", "rv_reverse") and not security.allow(f"u{uid}", "money")): raise Err("rate_limited", 429)
                action = ai.ask if name == "ask" else mfa.ACTIONS.get(name) or market.ACTIONS.get(name) or money.ACTIONS.get(name) or invest.ACTIONS.get(name) or derivs.ACTIONS.get(name) or security.ACTIONS.get(name) or idcheck.ACTIONS.get(name) or timorcoins.ACTIONS.get(name) or sporders.ACTIONS.get(name) or clocal.ACTIONS.get(name) or games.ACTIONS.get(name) or gridbot.ACTIONS.get(name) or reversal.ACTIONS.get(name) or ai_control.ACTIONS.get(name) or videos.ACTIONS.get(name) or sponsor.ACTIONS.get(name)
                if not action: raise Err("not_found", 404)
                result = action(c, uid, d)
                return self.send(200, {"ok": True} if result is None else result)
            if self.path == "/api/v1/requests":
                return self.send(201, {"code": extras.create_request(c, self.user(c)[0], d)})
            if self.path == "/api/v1/requests/view":
                self.user(c); q = extras.view_request(c, d); q.pop("owner"); return self.send(200, q)
            if self.path == "/api/v1/requests/pay":
                return self.send(201, {"ref": extras.pay_request(c, self.user(c)[0], d)})
            if self.path == "/api/v1/tickets":
                extras.ticket(c, self.user(c)[0], d); return self.send(201, {"ok": True})
            if self.path == "/api/v1/kyc":
                features.submit_kyc(c, self.user(c)[0], d); return self.send(201, {"ok": True})
            if self.path == "/api/v1/password":
                features.change_password(c, self.user(c)[0], d); return self.send(200, {"ok": True})
            if self.path.startswith("/api/v1/admin/"):
                uid, _, email = self.user(c)
                if not features.is_admin(email): raise Err("forbidden", 403)
                action = {"/api/v1/admin/review": features.review, "/api/v1/admin/credit": features.sandbox_credit,
                          "/api/v1/admin/reply": extras.reply,
                          "/api/v1/admin/topup": features.topup, "/api/v1/admin/grant": features.grant}.get(self.path)
                if action:
                    action(c, uid, d); return self.send(200, {"ok": True})
            raise Err("not_found", 404)
        except Err as e:
            self.send(e.status, {"error": e.code})
        except ValueError:
            self.send(400, {"error": "invalid_json"})
        except Exception:
            import traceback; traceback.print_exc()  # details stay in the server log, never in the response
            self.send(500, {"error": "server_error"})
        finally:
            c.close()

    def do_GET(self):
        import security
        g = connect()
        try: blocked = security.guard(g, self)  # bans and probe traps apply to every page, not only the API
        finally: g.close()
        if blocked: return self.send(403, {"error": blocked})
        if self.path == "/health": return self.send(200, {"ok": True})  # for an uptime monitor (keeps the free server awake and warns when it is down)
        static = {"/manifest.json": "application/manifest+json", "/icon.svg": "image/svg+xml", "/sw.js": "application/javascript", "/icon-192.png": "image/png", "/icon-512.png": "image/png",
                  "/icon-maskable-512.png": "image/png", "/apple-touch-icon.png": "image/png"}
        if self.path in static:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), self.path[1:]), "rb") as f:
                return self.send(200, f.read(), static[self.path])
        if self.path.split("?")[0] == "/":
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        self.handle_api("GET")

    def do_POST(self): self.handle_api("POST")

if __name__ == "__main__":
    sys.modules["app"] = sys.modules[__name__]
    import features
    features.ensure_admin(connect())
    if os.environ.get("ADMIN_RESET_2FA") == "1" and os.environ.get("ADMIN_EMAIL"):  # lost phone
        import mfa
        c = connect()
        row = c.execute("SELECT id FROM users WHERE email=?", (os.environ["ADMIN_EMAIL"].strip().lower(),)).fetchone()
        if row:
            mfa.remove(c, row[0])
            c.execute("DELETE FROM email_otp WHERE user_id=?", (row[0],))
    if sys.argv[1:2] == ["test-credit"]:  # sandbox only: python app.py test-credit email cents
        c = connect()
        email, cents = sys.argv[2].lower(), int(sys.argv[3])
        row = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if not row or not 0 < cents <= MAX_CENTS: sys.exit("invalid user or amount")
        print(post(c, None, secrets.token_hex(8), "system:sandbox", f"user:{row[0]}", "USD", cents,
                   "SANDBOX test credit (not real money)", allow_negative=True))
    else:
        host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))
        print(f"TIMOR PAY: http://{host}:{port}")
        import security, threading
        threading.Thread(target=security.watchdog, daemon=True).start()  # self-checks every minute while the server runs
        public = os.environ.get("RENDER_EXTERNAL_URL", "")  # Render sets this by itself
        if public.startswith("https://") and os.environ.get("KEEP_ALIVE") != "0":
            threading.Thread(target=security.keepalive, args=(public,), daemon=True).start()
        Server((host, port), Handler).serve_forever()
