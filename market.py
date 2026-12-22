"""Marketplace with escrow and couriers, private chat, video-call signalling."""
import re, secrets, time
import app, features
import money as fx_fees

SCHEMA = """
CREATE TABLE IF NOT EXISTS codes(order_id INTEGER PRIMARY KEY, code TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS disputes(order_id INTEGER PRIMARY KEY, opened_by INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS categories(listing_id INTEGER PRIMARY KEY, category TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS roles(user_id INTEGER PRIMARY KEY REFERENCES users(id), role TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listings(id INTEGER PRIMARY KEY, seller INTEGER NOT NULL REFERENCES users(id), title TEXT NOT NULL,
  cents INTEGER NOT NULL, fee INTEGER NOT NULL, place TEXT NOT NULL, photo TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, listing INTEGER NOT NULL REFERENCES listings(id),
  buyer INTEGER NOT NULL REFERENCES users(id), courier INTEGER, cents INTEGER NOT NULL, fee INTEGER NOT NULL,
  address TEXT NOT NULL, status TEXT NOT NULL, idem TEXT NOT NULL, UNIQUE(buyer, idem));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, sender INTEGER NOT NULL REFERENCES users(id),
  recipient INTEGER NOT NULL REFERENCES users(id), kind TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL);
"""

ROLES = ("buyer", "seller", "courier")
CATEGORIES = ("food", "restaurant", "clothes", "shoes", "electronics", "home", "beauty", "agri", "vehicle", "service", "other")

def role_of(c, uid):
    r = c.execute("SELECT role FROM roles WHERE user_id=?", (uid,)).fetchone()
    return r[0] if r else ""

def set_role(c, uid, d):
    """Chosen once; one account, one role."""
    role = d.get("role")
    if role not in ROLES: raise app.Err("invalid_role")
    if role_of(c, uid): raise app.Err("role_already_set", 409)
    c.execute("INSERT INTO roles VALUES(?,?)", (uid, role))

def need(c, uid, role):
    if role_of(c, uid) != role: raise app.Err("need_" + role + "_account", 403)

def money(d, key, low):
    v = d.get(key)
    if type(v) is not int or not low <= v <= features.DAILY_LIMIT: raise app.Err("invalid_amount")
    return v

def number(d, key):
    if type(d.get(key)) is not int: raise app.Err("invalid_id")
    return d[key]

def verified(c, uid):
    if features.profile(c, uid)["status"] != "approved": raise app.Err("kyc_required", 403)

def sell(c, uid, d):  # anyone registered may list; buying and delivering still need KYC
    need(c, uid, "seller")
    photo = d.get("photo", "")
    if not isinstance(photo, str) or len(photo) > 150000 or (photo and not re.fullmatch(r"data:image/jpeg;base64,[A-Za-z0-9+/=]+", photo)):
        raise app.Err("invalid_photo")
    import security
    if photo and not security.check_jpeg_data_url(photo): raise app.Err("invalid_photo")
    category = d.get("category", "other")
    if category not in CATEGORIES: raise app.Err("invalid_category")
    security.scan(c, uid, str(d.get("title", "")) + " " + str(d.get("place", "")), "listing")
    lid = c.execute("INSERT INTO listings(seller,title,cents,fee,place,photo) VALUES(?,?,?,?,?,?) RETURNING id",
              (uid, app.text(d, "title", 3, 80), money(d, "cents", 1), money(d, "fee", 0), app.text(d, "place", 2, 80), photo)).fetchone()[0]
    c.execute("INSERT INTO categories VALUES(?,?)", (lid, category))

def listings(c, uid, d):
    where, args = "l.active=1", []
    category, q = d.get("category", ""), d.get("q", "")
    if category in CATEGORIES:
        where, args = where + " AND COALESCE(k.category,'other')=?", [category]
    if isinstance(q, str) and q.strip():
        where, args = where + " AND LOWER(l.title) LIKE ?", args + ["%" + q.strip().lower()[:40] + "%"]
    rows = c.execute(f"""SELECT l.id,l.seller,u.name,l.title,l.cents,l.fee,l.place,l.photo,COALESCE(k.category,'other') FROM listings l
                        JOIN users u ON u.id=l.seller LEFT JOIN categories k ON k.listing_id=l.id
                        WHERE {where} ORDER BY l.id DESC LIMIT 30""", args).fetchall()
    keys = ("id", "seller", "name", "title", "cents", "fee", "place", "photo", "category")
    return [dict(zip(keys, r), mine=r[1] == uid) for r in rows]

def remove(c, uid, d):
    email = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]
    sql, args = "UPDATE listings SET active=0 WHERE id=?", [number(d, "id")]
    if not features.is_admin(email): sql, args = sql + " AND seller=?", args + [uid]
    if not c.execute(sql, args).rowcount: raise app.Err("forbidden", 403)

def buy(c, uid, d):
    need(c, uid, "buyer")
    verified(c, uid)
    address, idem, lid = app.text(d, "address", 3, 160), app.text(d, "key", 8, 64), number(d, "id")
    if c.execute("SELECT 1 FROM orders WHERE buyer=? AND idem=?", (uid, idem)).fetchone(): return
    row = c.execute("SELECT seller,cents,fee FROM listings WHERE id=? AND active=1", (lid,)).fetchone()
    if not row or row[0] == uid: raise app.Err("not_available")
    cents, fee = row[1], row[2]
    oid = c.execute("INSERT INTO orders(listing,buyer,cents,fee,address,status,idem) VALUES(?,?,?,?,?,'unpaid',?) RETURNING id",
                    (lid, uid, cents, fee, address, idem)).fetchone()[0]
    try:  # money is held in escrow, not sent to the seller yet
        app.post(c, None, f"order-{oid}-pay", f"user:{uid}", f"escrow:{oid}", "USD", cents + fee, f"Order #{oid}",
                 check=lambda: features.check_transfer(c, uid, cents + fee))
    except app.Err:
        c.execute("DELETE FROM orders WHERE id=?", (oid,))
        raise
    c.execute("UPDATE orders SET status='paid' WHERE id=?", (oid,))

def is_admin(c, uid):
    return features.is_admin(c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0])

def delivery_code(c, oid):
    c.execute("INSERT INTO codes(order_id,code) VALUES(?,?) ON CONFLICT(order_id) DO NOTHING", (oid, f"{secrets.randbelow(10**6):06d}"))
    return c.execute("SELECT code FROM codes WHERE order_id=?", (oid,)).fetchone()[0]

def orders(c, uid, d):
    rows = c.execute("""SELECT o.id,l.title,o.cents,o.fee,l.place,o.address,o.status,o.buyer,l.seller,o.courier,b.name,s.name
        FROM orders o JOIN listings l ON l.id=o.listing JOIN users b ON b.id=o.buyer JOIN users s ON s.id=l.seller
        WHERE o.status<>'unpaid' AND (o.buyer=? OR l.seller=? OR o.courier=? OR (o.courier IS NULL AND o.status='paid' AND o.fee>0 AND EXISTS(SELECT 1 FROM roles WHERE user_id=? AND role='courier')))
        OR (o.status='disputed' AND ?=1)
        ORDER BY o.id DESC LIMIT 50""", (uid, uid, uid, uid, int(is_admin(c, uid)))).fetchall()
    admin = is_admin(c, uid)
    out = []
    for oid, title, cents, fee, place, address, status, buyer, seller, courier, bname, sname in rows:
        role = "buyer" if uid == buyer else "seller" if uid == seller else "courier" if uid == courier else "admin" if admin and status == "disputed" else "open"
        x = {"id": oid, "title": title, "cents": cents, "fee": fee, "place": place, "status": status, "role": role}
        if role != "open":  # address and contacts only for people in this order
            x.update(address=address, contacts=[{"id": i, "name": n} for i, n in ((buyer, bname), (seller, sname)) if i != uid])
            if courier and courier != uid:
                x["contacts"].append({"id": courier, "name": c.execute("SELECT name FROM users WHERE id=?", (courier,)).fetchone()[0]})
        if role == "buyer" and status not in ("completed", "cancelled"):
            x["code"] = delivery_code(c, oid)
        if status == "disputed":
            x["reason"] = c.execute("SELECT reason FROM disputes WHERE order_id=?", (oid,)).fetchone()[0]
        x["has_courier"] = courier is not None
        out.append(x)
    return out

def step(c, uid, d):
    oid, action = number(d, "id"), d.get("action")
    row = c.execute("""SELECT o.buyer,l.seller,o.courier,o.cents,o.fee,o.status FROM orders o
                       JOIN listings l ON l.id=o.listing WHERE o.id=?""", (oid,)).fetchone()
    if not row: raise app.Err("not_found", 404)
    buyer, seller, courier, cents, fee, status = row
    def move(sql, *args):
        if not c.execute(sql, args).rowcount: raise app.Err("not_allowed", 409)
    def release(part, to, amount, sale=False):
        extra = {}
        if sale:  # 0.11% platform fee is taken from the seller's payout, so refunds stay whole
            fs = fx_fees.fee_split(c, to, amount, "sale", "USD", f"escrow:{oid}")
            amount -= fs["fee"]; extra = {"legs": fs["legs"], "after": fs["after"]}
        app.post(c, None, f"order-{oid}-{part}", f"escrow:{oid}", f"user:{to}", "USD", amount, f"Order #{oid} {part}", **extra)
    def settle():
        release("seller", seller, cents, True)
        if fee: release("fee", courier or buyer, fee)  # no courier: fee returns to buyer
    def complete(*allowed):
        if status != "completed":  # repeating finishes an interrupted payout
            marks = ",".join("?" * len(allowed))
            move(f"UPDATE orders SET status='completed' WHERE id=? AND status IN ({marks})", oid, *allowed)
        settle()
    def refund(*allowed):
        if status != "cancelled":
            marks = ",".join("?" * len(allowed))
            move(f"UPDATE orders SET status='cancelled' WHERE id=? AND status IN ({marks})", oid, *allowed)
        release("refund", buyer, cents + fee)

    if action == "accept" and uid not in (buyer, seller) and fee > 0:
        need(c, uid, "courier")
        verified(c, uid)
        move("UPDATE orders SET courier=?, status='accepted' WHERE id=? AND status='paid' AND courier IS NULL", uid, oid)
    elif action == "drop" and uid == courier:  # only before the goods are handed over
        move("UPDATE orders SET courier=NULL, status='paid' WHERE id=? AND status='accepted'", oid)
    elif action == "pickup" and uid == seller:
        move("UPDATE orders SET status='shipped' WHERE id=? AND status='accepted'", oid)
    elif action == "deliver" and uid == (courier or seller):
        if status not in ("shipped" if courier else "paid", "completed"): raise app.Err("not_allowed", 409)
        code = delivery_code(c, oid)
        if c.execute("SELECT tries FROM codes WHERE order_id=?", (oid,)).fetchone()[0] >= 5: raise app.Err("code_locked", 429)
        if d.get("code") != code:
            c.execute("UPDATE codes SET tries=tries+1 WHERE order_id=?", (oid,))
            raise app.Err("wrong_code")
        complete("shipped" if courier else "paid")
    elif action == "confirm" and uid == buyer:
        complete("paid", "shipped", "delivered")
    elif action == "cancel" and uid in (buyer, seller):
        if status not in ("paid", "cancelled") or courier: raise app.Err("not_allowed", 409)
        refund("paid")
    elif action == "dispute" and uid in (buyer, seller, courier):
        reason = app.text(d, "reason", 5, 300)
        move("UPDATE orders SET status='disputed' WHERE id=? AND status IN ('paid','accepted','shipped','delivered')", oid)
        c.execute("INSERT INTO disputes VALUES(?,?,?) ON CONFLICT(order_id) DO NOTHING", (oid, uid, reason))
    elif action in ("admin_pay", "admin_refund") and is_admin(c, uid) and uid not in (buyer, seller, courier):
        if not c.execute("SELECT 1 FROM disputes WHERE order_id=?", (oid,)).fetchone(): raise app.Err("not_allowed", 409)
        complete("disputed") if action == "admin_pay" else refund("disputed")
        features.log(c, uid, action, f"order:{oid}")
    else:
        raise app.Err("not_allowed", 409)

def send(c, uid, d):
    kind = d.get("kind", "text")
    if kind not in ("text", "offer", "answer", "end"): raise app.Err("invalid_kind")
    body = app.text(d, "body", 1, 1000 if kind == "text" else 25000)
    if "email" in d:
        row = c.execute("SELECT id FROM users WHERE email=?", (app.text(d, "email").lower(),)).fetchone()
    else:
        row = c.execute("SELECT id FROM users WHERE id=?", (number(d, "to"),)).fetchone()
    if not row or row[0] == uid: raise app.Err("invalid_recipient")
    recent = c.execute("SELECT COUNT(*) FROM messages WHERE sender=? AND created>?", (uid, time.time() - 60)).fetchone()[0]
    if recent >= 30: raise app.Err("too_many_messages", 429)
    if kind == "text":
        import security; security.scan(c, uid, body, "chat")
    c.execute("INSERT INTO messages(sender,recipient,kind,body,created) VALUES(?,?,?,?,?)", (uid, row[0], kind, body, time.time()))
    return {"to": row[0]}

def chats(c, uid, d):
    rows = c.execute("""SELECT u.id,u.name,MAX(m.id) AS last FROM messages m
        JOIN users u ON u.id=CASE WHEN m.sender=? THEN m.recipient ELSE m.sender END
        WHERE (m.sender=? OR m.recipient=?) AND m.kind='text' GROUP BY u.id,u.name ORDER BY last DESC LIMIT 30""", (uid, uid, uid))
    return [{"id": r[0], "name": r[1]} for r in rows.fetchall()]

def thread(c, uid, d):
    other = number(d, "with")
    rows = c.execute("""SELECT sender,body,created FROM messages WHERE kind='text' AND ((sender=? AND recipient=?) OR (sender=? AND recipient=?))
                        ORDER BY id DESC LIMIT 50""", (uid, other, other, uid)).fetchall()
    return [{"mine": r[0] == uid, "body": r[1], "time": r[2]} for r in reversed(rows)]

def signals(c, uid, d):
    """Recent call messages addressed to me."""
    rows = c.execute("""SELECT m.id,m.sender,u.name,m.kind,m.body FROM messages m JOIN users u ON u.id=m.sender
        WHERE m.recipient=? AND m.kind<>'text' AND m.created>? AND m.id>? ORDER BY m.id""",
        (uid, time.time() - 60, number(d, "after")))
    return [dict(zip(("id", "from", "name", "kind", "body"), r)) for r in rows.fetchall()]

ACTIONS = {f.__name__: f for f in (set_role, sell, listings, remove, buy, orders, step, send, chats, thread, signals)}
