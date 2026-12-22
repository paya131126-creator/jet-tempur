"""Sponsored promotions: the admin promotes any activity, business, event or video inside the app. Every promotion is shown with a fixed "Sponsor" label
(the label is drawn by the page, it is not part of the stored text), links must be https, images are small checked JPEGs, and the admin sees views and clicks."""
import re, time
from urllib.parse import urlparse
import app, features, security

SCHEMA = """
CREATE TABLE IF NOT EXISTS promos(id INTEGER PRIMARY KEY, admin_id INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, link TEXT NOT NULL, image TEXT NOT NULL, place TEXT NOT NULL, video_id INTEGER, starts REAL NOT NULL, ends REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, views INTEGER NOT NULL DEFAULT 0, clicks INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS promoprice(days INTEGER PRIMARY KEY, cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS promo_orders(id INTEGER PRIMARY KEY, promo_id INTEGER NOT NULL, user_id INTEGER NOT NULL, days INTEGER NOT NULL, cents INTEGER NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, decided REAL, reason TEXT NOT NULL DEFAULT '', okey TEXT NOT NULL, UNIQUE(user_id, okey));
"""
PLACES, SHOWN = ("home", "video", "all"), 4
DEFAULT_PRICES = {1: 100, 3: 250, 7: 500, 30: 1500}  # US cents (sandbox money): 1 day, 3 days, 1 week, 1 month
MAX_PENDING = 3

def _is_admin(c, uid): return features.is_admin(c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0])

def _admin(c, uid):
    if not _is_admin(c, uid): raise app.Err("forbidden", 403)

def _link(v):
    if v in (None, ""): return ""
    if not isinstance(v, str) or len(v) > 300: raise app.Err("bad_promo_link")
    u = urlparse(v.strip())
    h = u.hostname or ""
    if u.scheme != "https" or "." not in h or u.username or u.password or re.fullmatch(r"[\d.]+", h) or h.startswith("xn--") or ".xn--" in h: raise app.Err("bad_promo_link")
    return v.strip()

def _content(c, uid, d, own_video=False):
    title, body = app.text(d, "title", 2, 80), (d.get("body") or "")
    if not isinstance(body, str) or len(body) > 300: raise app.Err("invalid_body")
    link, place = _link(d.get("link")), d.get("place", "all")
    if place not in PLACES: raise app.Err("invalid_place")
    image = d.get("image") or ""
    if image and (not isinstance(image, str) or len(image) > 150000 or not re.fullmatch(r"data:image/jpeg;base64,[A-Za-z0-9+/=]+", image) or not security.check_jpeg_data_url(image)): raise app.Err("invalid_photo")
    vid = d.get("video_id")
    if vid is not None:
        r = c.execute("SELECT user_id FROM videos WHERE id=?", (vid,)).fetchone() if type(vid) is int else None
        if not r or (own_video and r[0] != uid): raise app.Err("not_found", 404)
    if not (link or vid or body.strip()): raise app.Err("invalid_body")
    security.scan(c, uid, title + " " + body, "sponsor")
    return dict(title=title, body=body.strip(), link=link, image=image, place=place, vid=vid)

def pm_save(c, uid, d):
    _admin(c, uid)
    k = _content(c, uid, d)
    days = d.get("days", 7)
    if type(days) is not int or not 1 <= days <= 90: raise app.Err("invalid_days")
    now, active = time.time(), 0 if d.get("active") is False else 1
    pid = d.get("id")
    if pid is None:
        c.execute("INSERT INTO promos(admin_id,title,body,link,image,place,video_id,starts,ends,active,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (uid, k["title"], k["body"], k["link"], k["image"], k["place"], k["vid"], now, now + days * 86400, active, now))
        pid = c.execute("SELECT MAX(id) FROM promos").fetchone()[0]
    else:
        if type(pid) is not int or not c.execute("SELECT 1 FROM promos WHERE id=?", (pid,)).fetchone(): raise app.Err("not_found", 404)
        c.execute("UPDATE promos SET title=?,body=?,link=?,image=?,place=?,video_id=?,ends=?,active=? WHERE id=?", (k["title"], k["body"], k["link"], k["image"], k["place"], k["vid"], now + days * 86400, active, pid))
    features.log(c, uid, "promo_saved", f"promo {pid}")
    return {"id": pid}

# ---------- paid promotions by users ----------
def prices(c):
    for dd, cents in DEFAULT_PRICES.items(): c.execute("INSERT INTO promoprice(days,cents) VALUES(?,?) ON CONFLICT(days) DO NOTHING", (dd, cents))
    return {r[0]: r[1] for r in c.execute("SELECT days,cents FROM promoprice ORDER BY days").fetchall()}

def pm_prices(c, uid, d): return [{"days": k, "cents": v} for k, v in prices(c).items()]

def pm_set_price(c, uid, d):
    _admin(c, uid)
    days, cents = d.get("days"), d.get("cents")
    if days not in DEFAULT_PRICES or type(cents) is not int or not 10 <= cents <= 1_000_000: raise app.Err("invalid_days")
    prices(c); c.execute("UPDATE promoprice SET cents=? WHERE days=?", (cents, days)); features.log(c, uid, "promo_price", f"{days}d={cents}")

def _refund(c, admin, oid, pid, owner, cents, key, note):
    app.post(c, admin, key, f"promoesc:{pid}", f"user:{owner}", "USD", cents, note)

def pm_order(c, uid, d):
    """A user pays for a promotion (price by length). The money waits in escrow until the admin approves; a rejected or cancelled order is refunded (the 0.11% fee is not)."""
    import money
    if _is_admin(c, uid): raise app.Err("admin_free")
    okey = app.text(d, "key", 8, 64)
    old = c.execute("SELECT id FROM promo_orders WHERE user_id=? AND okey=?", (uid, okey)).fetchone()
    if old: return {"order": old[0]}
    days = d.get("days"); price = prices(c).get(days) if type(days) is int else None
    if not price: raise app.Err("invalid_days")
    k = _content(c, uid, d, own_video=True)
    if c.execute("SELECT COUNT(*) FROM promo_orders WHERE user_id=? AND status='pending'", (uid,)).fetchone()[0] >= MAX_PENDING: raise app.Err("promo_limit", 429)
    now = time.time()
    c.execute("INSERT INTO promos(admin_id,title,body,link,image,place,video_id,starts,ends,active,created) VALUES(?,?,?,?,?,?,?,?,?,0,?)", (uid, k["title"], k["body"], k["link"], k["image"], k["place"], k["vid"], now, now, now))
    pid = c.execute("SELECT MAX(id) FROM promos").fetchone()[0]
    c.execute("INSERT INTO promo_orders(promo_id,user_id,days,cents,status,created,okey) VALUES(?,?,?,?,'pending',?,?)", (pid, uid, days, price, now, okey))
    oid = c.execute("SELECT MAX(id) FROM promo_orders").fetchone()[0]
    fs = money.fee_split(c, uid, price, "promo", "USD")
    try: app.post(c, uid, f"promo-{pid}-{okey}", f"user:{uid}", f"promoesc:{pid}", "USD", price, f"Promotion {days} days", legs=fs["legs"], after=fs["after"], check=lambda: features.check_transfer(c, uid, price))
    except Exception:
        c.execute("DELETE FROM promo_orders WHERE id=?", (oid,)); c.execute("DELETE FROM promos WHERE id=?", (pid,)); raise
    return {"order": oid, "cents": price, "fee": fs["fee"]}

def _order(c, oid, pending=True):
    r = c.execute("SELECT id,promo_id,user_id,days,cents,status FROM promo_orders WHERE id=?", (oid,)).fetchone() if type(oid) is int else None
    if not r: raise app.Err("not_found", 404)
    if pending and r[5] != "pending": raise app.Err("order_not_pending", 409)
    return r

def pm_cancel(c, uid, d):
    o = _order(c, d.get("id"))
    if o[2] != uid: raise app.Err("forbidden", 403)
    c.execute("UPDATE promo_orders SET status='cancelled', decided=? WHERE id=?", (time.time(), o[0]))
    _refund(c, uid, o[0], o[1], o[2], o[4], f"promo-cancel-{o[0]}", "Promotion cancelled: refund")

def pm_orders(c, uid, d):
    _admin(c, uid)
    rows = c.execute("SELECT o.id,o.days,o.cents,o.created,u.email,p.title,p.body,p.link,p.image,p.place FROM promo_orders o JOIN users u ON u.id=o.user_id JOIN promos p ON p.id=o.promo_id WHERE o.status='pending' ORDER BY o.id LIMIT 50").fetchall()
    return [dict(zip(("id", "days", "cents", "created", "email", "title", "body", "link", "image", "place"), r)) for r in rows]

def pm_decide(c, uid, d):
    _admin(c, uid)
    o = _order(c, d.get("id"))
    ok = d.get("approve")
    if type(ok) is not bool: raise app.Err("invalid_request")
    now = time.time()
    if ok:
        import money
        app.post(c, uid, f"promo-ok-{o[0]}", f"promoesc:{o[1]}", money.admin_account(c), "USD", o[4], "Promotion revenue")
        c.execute("UPDATE promos SET active=1, starts=?, ends=? WHERE id=?", (now, now + o[3] * 86400, o[1]))
        c.execute("UPDATE promo_orders SET status='approved', decided=? WHERE id=?", (now, o[0]))
    else:
        reason = app.text(d, "reason", 5, 140)
        _refund(c, uid, o[0], o[1], o[2], o[4], f"promo-no-{o[0]}", "Promotion rejected: refund")
        c.execute("UPDATE promo_orders SET status='rejected', decided=?, reason=? WHERE id=?", (now, reason, o[0]))
    features.log(c, uid, "promo_approved" if ok else "promo_rejected", f"order {o[0]} user {o[2]}")

def pm_mine(c, uid, d):
    rows = c.execute("SELECT o.id,o.days,o.cents,o.status,o.reason,p.title,p.ends,p.views,p.clicks FROM promo_orders o JOIN promos p ON p.id=o.promo_id WHERE o.user_id=? ORDER BY o.id DESC LIMIT 30", (uid,)).fetchall()
    return [dict(zip(("id", "days", "cents", "status", "reason", "title", "ends", "views", "clicks"), r[:6] + (r[6], int(r[7]), int(r[8])))) for r in rows]

def _row(c, r, admin=False):
    o = {"id": r[0], "title": r[1], "body": r[2], "link": r[3], "host": urlparse(r[3]).hostname or "", "image": r[4], "place": r[5], "video": None}
    if r[6]:
        v = c.execute("SELECT platform,vid,title FROM videos WHERE id=? AND hidden=0", (r[6],)).fetchone()
        if v: o["video"] = {"id": r[6], "platform": v[0], "vid": v[1], "title": v[2]}
    if admin: o.update(ends=r[7], active=bool(r[8]), views=int(r[9]), clicks=int(r[10]))
    return o

COLS = "id,title,body,link,image,place,video_id,ends,active,views,clicks"

def pm_list(c, uid, d):
    """Active promotions for a place ("home" or "video"); counts one view for each."""
    place = d.get("place")
    if place not in ("home", "video"): raise app.Err("invalid_place")
    now = time.time()
    rows = c.execute(f"SELECT {COLS} FROM promos WHERE active=1 AND starts<=? AND ends>=? AND (place=? OR place='all') ORDER BY id DESC LIMIT ?", (now, now, place, SHOWN)).fetchall()
    for r in rows: c.execute("UPDATE promos SET views=views+1 WHERE id=?", (r[0],))
    return [_row(c, r) for r in rows]

def pm_click(c, uid, d):
    pid = d.get("id")
    if type(pid) is int: c.execute("UPDATE promos SET clicks=clicks+1 WHERE id=? AND active=1", (pid,))

def pm_admin_list(c, uid, d):
    _admin(c, uid)
    return [_row(c, r, True) for r in c.execute(f"SELECT {COLS} FROM promos ORDER BY id DESC LIMIT 100").fetchall()]

def pm_delete(c, uid, d):
    _admin(c, uid)
    if type(d.get("id")) is not int: raise app.Err("not_found", 404)
    c.execute("DELETE FROM promos WHERE id=?", (d["id"],)); features.log(c, uid, "promo_deleted", f"promo {d['id']}")

ACTIONS = {f.__name__: f for f in (pm_save, pm_list, pm_click, pm_admin_list, pm_delete, pm_prices, pm_set_price, pm_order, pm_cancel, pm_orders, pm_decide, pm_mine)}
