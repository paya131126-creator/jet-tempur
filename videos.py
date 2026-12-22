"""Music, karaoke and short videos inside the app. Nobody uploads a video here: a person pastes a YouTube or TikTok link, the server extracts the
video id with a strict pattern and stores only that id. The page builds the official embed player from the id, so the video stays on YouTube/TikTok
(their player, their rights, their ads). Users can report; 3 reports hide a video until the admin looks; the admin can delete or restore."""
import re, time
from urllib.parse import urlparse, parse_qs
import app, db, features, security

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, platform TEXT NOT NULL, vid TEXT NOT NULL, title TEXT NOT NULL, cat TEXT NOT NULL, created REAL NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, UNIQUE(platform, vid));
CREATE TABLE IF NOT EXISTS vlikes(video_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(video_id, user_id));
CREATE TABLE IF NOT EXISTS vviews(video_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day INTEGER NOT NULL, PRIMARY KEY(video_id, user_id, day));
CREATE TABLE IF NOT EXISTS vreports(video_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created REAL NOT NULL, PRIMARY KEY(video_id, user_id));
"""
CATS, PER_DAY, PAGE, HIDE_AT = ("music", "karaoke", "other"), 10, 15, 3
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com"}
TT_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}
YT_ID, TT_ID = re.compile(r"[A-Za-z0-9_-]{11}"), re.compile(r"\d{8,25}")

def parse(url):
    """('youtube', id) or ('tiktok', id) from a pasted link; anything else is refused (short TikTok links cannot be checked without opening them)."""
    if not isinstance(url, str) or len(url) > 300: raise app.Err("bad_video_link")
    u = urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname: raise app.Err("bad_video_link")
    host, parts = u.hostname.lower(), [p for p in u.path.split("/") if p]
    if host == "youtu.be" and parts and YT_ID.fullmatch(parts[0]): return "youtube", parts[0]
    if host in YT_HOSTS:
        v = parse_qs(u.query).get("v", [""])[0] if parts[:1] == ["watch"] else (parts[1] if len(parts) > 1 and parts[0] in ("shorts", "embed", "live", "v") else "")
        if YT_ID.fullmatch(v or ""): return "youtube", v
    if host in TT_HOSTS:
        vid = parts[2] if len(parts) >= 3 and parts[0].startswith("@") and parts[1] == "video" else (parts[2] if len(parts) >= 3 and parts[:2] == ["embed", "v2"] else "")
        if TT_ID.fullmatch(vid or ""): return "tiktok", vid
    raise app.Err("bad_video_link")

def _admin(c, uid): return features.is_admin(c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0])

def vd_add(c, uid, d):
    platform, vid = parse(d.get("url"))
    title = app.text(d, "title", 2, 100)
    cat = d.get("cat")
    if cat not in CATS: raise app.Err("invalid_cat")
    security.scan(c, uid, title, "video title")
    if c.execute("SELECT COUNT(*) FROM videos WHERE user_id=? AND created>?", (uid, time.time() - 86400)).fetchone()[0] >= PER_DAY: raise app.Err("video_limit", 429)
    if c.execute("SELECT 1 FROM videos WHERE platform=? AND vid=?", (platform, vid)).fetchone(): raise app.Err("video_exists", 409)
    try: c.execute("INSERT INTO videos(user_id,platform,vid,title,cat,created) VALUES(?,?,?,?,?,?)", (uid, platform, vid, title, cat, time.time()))
    except db.IntegrityError: raise app.Err("video_exists", 409)
    return {"id": c.execute("SELECT MAX(id) FROM videos").fetchone()[0]}

def vd_list(c, uid, d):
    """sort: new (default, cursor 'before'), top (most watched, 'offset') or seen (what I watched, newest first, 'offset')."""
    admin, cat, before, sort, off = _admin(c, uid), d.get("cat"), d.get("before"), d.get("sort", "new"), d.get("offset", 0)
    if sort not in ("new", "top", "seen") or type(off) is not int or off < 0: raise app.Err("invalid_request")
    q, p = ("SELECT v.id,v.platform,v.vid,v.title,v.cat,v.user_id,u.name,v.created,v.hidden,(SELECT COUNT(*) FROM vlikes l WHERE l.video_id=v.id),(SELECT COUNT(*) FROM vlikes l WHERE l.video_id=v.id AND l.user_id=?),"
            "(SELECT COUNT(*) FROM vreports r WHERE r.video_id=v.id),(SELECT COUNT(*) FROM vviews w WHERE w.video_id=v.id) FROM videos v JOIN users u ON u.id=v.user_id WHERE 1=1"), [uid]
    if not admin: q += " AND v.hidden=0"
    if cat in CATS: q += " AND v.cat=?"; p.append(cat)
    if sort == "new":
        if type(before) is int: q += " AND v.id<?"; p.append(before)
        q += " ORDER BY v.id DESC LIMIT ?"; p.append(PAGE + 1)
    else:
        if sort == "seen": q += " AND v.id IN (SELECT video_id FROM vviews WHERE user_id=?)"; p.append(uid)
        order = "(SELECT MAX(day) FROM vviews w WHERE w.video_id=v.id AND w.user_id=?) DESC, v.id DESC" if sort == "seen" else "(SELECT COUNT(*) FROM vviews w WHERE w.video_id=v.id) DESC, v.id DESC"
        if sort == "seen": p.append(uid)
        q += f" ORDER BY {order} LIMIT ? OFFSET ?"; p += [PAGE + 1, off]
    rows = c.execute(q, p).fetchall()
    out = [{"id": r[0], "platform": r[1], "vid": r[2], "title": r[3], "cat": r[4], "mine": r[5] == uid, "by": r[6], "created": r[7], "hidden": bool(r[8]), "likes": int(r[9]), "liked": bool(r[10]), "reports": int(r[11]) if admin else 0, "views": int(r[12])} for r in rows[:PAGE]]
    return {"videos": out, "more": len(rows) > PAGE}

def vd_view(c, uid, d):
    """Called when somebody presses play: remembered per person and day (for 'what I watched' and 'most watched'). Only the link is stored, never the video itself."""
    vid = d.get("id"); _exists(c, vid)
    try: c.execute("INSERT INTO vviews(video_id,user_id,day) VALUES(?,?,?)", (vid, uid, int(time.time() // 86400)))
    except db.IntegrityError: pass

def _exists(c, vid):
    if type(vid) is not int or not c.execute("SELECT 1 FROM videos WHERE id=?", (vid,)).fetchone(): raise app.Err("not_found", 404)

def vd_like(c, uid, d):
    vid = d.get("id"); _exists(c, vid)
    if c.execute("DELETE FROM vlikes WHERE video_id=? AND user_id=?", (vid, uid)).rowcount: return {"liked": False}
    try: c.execute("INSERT INTO vlikes(video_id,user_id) VALUES(?,?)", (vid, uid))
    except db.IntegrityError: pass
    return {"liked": True}

def vd_report(c, uid, d):
    vid = d.get("id"); _exists(c, vid)
    if not c.execute("SELECT 1 FROM vreports WHERE video_id=? AND user_id=?", (vid, uid)).fetchone():
        try: c.execute("INSERT INTO vreports(video_id,user_id,created) VALUES(?,?,?)", (vid, uid, time.time()))
        except db.IntegrityError: pass
    n = c.execute("SELECT COUNT(*) FROM vreports WHERE video_id=?", (vid,)).fetchone()[0]
    if n >= HIDE_AT and c.execute("UPDATE videos SET hidden=1 WHERE id=? AND hidden=0", (vid,)).rowcount: security.alert(c, "video_reported", "warn", f"Video {vid} hidden after {n} reports (Video page, admin view)")

def vd_delete(c, uid, d):
    vid = d.get("id"); _exists(c, vid)
    owner = c.execute("SELECT user_id FROM videos WHERE id=?", (vid,)).fetchone()[0]
    if owner != uid and not _admin(c, uid): raise app.Err("forbidden", 403)
    for t in ("vlikes", "vreports", "vviews"): c.execute(f"DELETE FROM {t} WHERE video_id=?", (vid,))
    c.execute("DELETE FROM videos WHERE id=?", (vid,))
    if owner != uid: features.log(c, uid, "video_deleted", f"video {vid} of user {owner}")

def vd_restore(c, uid, d):
    if not _admin(c, uid): raise app.Err("forbidden", 403)
    vid = d.get("id"); _exists(c, vid)
    c.execute("DELETE FROM vreports WHERE video_id=?", (vid,)); c.execute("UPDATE videos SET hidden=0 WHERE id=?", (vid,))

ACTIONS = {f.__name__: f for f in (vd_add, vd_list, vd_view, vd_like, vd_report, vd_delete, vd_restore)}
