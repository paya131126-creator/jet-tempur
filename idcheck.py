"""Identity check: ID document (passport / electoral card / BI) + live face test. Images are encrypted at rest; an admin compares them by eye."""
import base64, hashlib, hmac, os, secrets, time
import app, features

SCHEMA = """
CREATE TABLE IF NOT EXISTS idchecks(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), doc_type TEXT NOT NULL, doc_tag TEXT NOT NULL,
  doc_last TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, reviewed REAL NULL, dup INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS idfiles(check_id INTEGER NOT NULL REFERENCES idchecks(id), slot TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(check_id, slot));
CREATE TABLE IF NOT EXISTS idchallenges(user_id INTEGER PRIMARY KEY REFERENCES users(id), nonce TEXT NOT NULL, gesture TEXT NOT NULL, expires REAL NOT NULL);
"""
DOCS = ("passport", "electoral", "bi")
GESTURES = ("left", "right", "up", "smile")
SLOTS = ("front", "back", "selfie1", "selfie2")
MAX_IMG = 420_000  # bytes per image after decoding

def _secret():
    s = os.environ.get("KYC_SECRET", "")
    if len(s) < 24: raise app.Err("idcheck_unavailable", 503)  # fail closed: never store ID photos unencrypted
    return s.encode()

def _fernet():
    try: from cryptography.fernet import Fernet
    except ImportError: raise app.Err("idcheck_unavailable", 503)
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"enc|" + _secret()).digest()))

def _tag(doc_type, number):
    return hmac.new(_secret(), f"{doc_type}:{number}".encode(), hashlib.sha256).hexdigest()

def _image(v, required=True):
    if v in (None, ""):
        if required: raise app.Err("invalid_image")
        return None
    if not isinstance(v, str) or len(v) > MAX_IMG * 4 // 3 + 100: raise app.Err("invalid_image")
    if v.startswith("data:image/jpeg;base64,"): v = v.split(",", 1)[1]
    try: raw = base64.b64decode(v, validate=True)
    except Exception: raise app.Err("invalid_image")
    import security
    if not 2_000 < len(raw) <= MAX_IMG or not security.check_jpeg_bytes(raw): raise app.Err("invalid_image")
    return raw

def id_challenge(c, uid, d):
    _secret()
    g, nonce, exp = secrets.choice(GESTURES), secrets.token_urlsafe(12), time.time() + 600
    c.execute("INSERT INTO idchallenges(user_id,nonce,gesture,expires) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET nonce=excluded.nonce, gesture=excluded.gesture, expires=excluded.expires", (uid, nonce, g, exp))
    return {"gesture": g, "nonce": nonce, "expires": exp}

def id_status(c, uid, d):
    r = c.execute("SELECT doc_type,doc_last,status,created FROM idchecks WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    return {"status": r[2], "doc_type": r[0], "last": r[1], "created": r[3]} if r else {"status": "none"}

def id_submit(c, uid, d):
    f = _fernet()
    if features.profile(c, uid)["status"] == "none": raise app.Err("kyc_first", 409)
    cur = id_status(c, uid, {})["status"]
    if cur in ("pending", "approved"): raise app.Err("id_pending", 409)
    dt = d.get("doc_type")
    if dt not in DOCS: raise app.Err("invalid_doc_type")
    num = "".join(ch for ch in str(d.get("doc_number", "")).upper() if ch.isalnum())
    if not 5 <= len(num) <= 24: raise app.Err("invalid_doc_number")
    ch = c.execute("SELECT nonce,expires FROM idchallenges WHERE user_id=?", (uid,)).fetchone()
    if not ch or not isinstance(d.get("nonce"), str) or not hmac.compare_digest(ch[0], d["nonce"]) or ch[1] < time.time(): raise app.Err("challenge_expired", 409)
    imgs = {"front": _image(d.get("front")), "back": _image(d.get("back"), False), "selfie1": _image(d.get("selfie1")), "selfie2": _image(d.get("selfie2"))}
    got = [v for v in imgs.values() if v]
    if len({hashlib.sha256(v).digest() for v in got}) != len(got): raise app.Err("invalid_image")  # the same picture twice
    tag = _tag(dt, num)
    dup = 1 if c.execute("SELECT 1 FROM idchecks WHERE doc_tag=? AND user_id<>? AND status IN ('pending','approved')", (tag, uid)).fetchone() else 0
    cid = c.execute("INSERT INTO idchecks(user_id,doc_type,doc_tag,doc_last,status,created,dup) VALUES(?,?,?,?,'pending',?,?) RETURNING id", (uid, dt, tag, num[-3:], time.time(), dup)).fetchone()[0]
    for slot, raw in imgs.items():
        if raw: c.execute("INSERT INTO idfiles(check_id,slot,data) VALUES(?,?,?)", (cid, slot, f.encrypt(raw)))
    c.execute("DELETE FROM idchallenges WHERE user_id=?", (uid,))
    features.log(c, uid, "id_submitted", f"{dt} check:{cid}")
    return {"ok": True}

def summary(c, uid):
    """For the admin queue: the newest ID check of a user."""
    r = c.execute("SELECT id,doc_type,doc_last,status,dup FROM idchecks WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    if not r: return None
    slots = [s for (s,) in c.execute("SELECT slot FROM idfiles WHERE check_id=?", (r[0],)).fetchall()]
    return {"id": r[0], "doc_type": r[1], "last": r[2], "status": r[3], "dup": bool(r[4]), "slots": slots}

def image(c, admin, check_id, slot):
    """Decrypted picture for the admin. Every view is written to the audit log."""
    if slot not in SLOTS or type(check_id) is not int: raise app.Err("not_found", 404)
    r = c.execute("SELECT data FROM idfiles WHERE check_id=? AND slot=?", (check_id, slot)).fetchone()
    if not r: raise app.Err("not_found", 404)
    raw = r[0]
    try: out = _fernet().decrypt(bytes(raw))
    except Exception: raise app.Err("not_found", 404)
    features.log(c, admin, "id_viewed", f"check:{check_id} {slot}")
    return out

def require_for_approval(c, uid):
    """Called by features.review: a profile cannot be approved without a submitted ID + face test."""
    if not c.execute("SELECT 1 FROM idchecks WHERE user_id=? AND status IN ('pending','approved')", (uid,)).fetchone(): raise app.Err("id_check_missing", 409)

def finish(c, uid, ok):
    c.execute("UPDATE idchecks SET status=?, reviewed=? WHERE user_id=? AND status='pending'", ("approved" if ok else "rejected", time.time(), uid))

ACTIONS = {f.__name__: f for f in (id_challenge, id_status, id_submit)}
