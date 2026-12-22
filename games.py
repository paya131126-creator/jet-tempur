"""Game coins and two-player games: Lelang Duel (an auction for a shared pot) and Biliar (billiards).
ALL MONEY HERE IS TEST MONEY. To play, a user first exchanges USD (test money) into game coins (1 coin = 0.01 USD) in a personal game wallet account game:{uid};
stakes are locked in an escrow account gm:{id} of the ledger and paid out exactly once. The house keeps nothing from a match."""
import json, math, time
import app, features, invest, pool
import money as fx_fees

SCHEMA = """CREATE TABLE IF NOT EXISTS gmatches(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, p1 INTEGER NOT NULL REFERENCES users(id), p2 INTEGER NULL REFERENCES users(id),
  stake BIGINT NOT NULL, status TEXT NOT NULL, turn INTEGER NULL, state TEXT NOT NULL, winner INTEGER NULL, ver INTEGER NOT NULL, deadline REAL NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS gmatches_status ON gmatches(status, kind);"""
KINDS = ("auction", "pool")
MIN_STAKE, MAX_STAKE = 100, 1_000_000
MOVE_SECS = {"auction": 45, "pool": 60}
OPEN_SECS, MAX_SHOTS, WIN_SCORE = 3600, 60, 5

def _approved(c, uid):
    if features.profile(c, uid)["status"] != "approved" and not invest._admin(c, uid): raise app.Err("kyc_required", 403)

def _unfrozen(c, uid):
    if c.execute("SELECT 1 FROM freezes WHERE user_id=?", (uid,)).fetchone(): raise app.Err("account_frozen", 403)

def coins(c, uid): return int(app.balance(c, f"game:{uid}", "USD"))

# ---------- game coin wallet ----------
def gm_wallet(c, uid, d): return {"coins": coins(c, uid), "rate": "100 coins = USD 1"}

def gm_buy(c, uid, d):
    """USD to game coins. A game stake can only come from game coins."""
    key, cents = app.text(d, "key", 8, 64), d.get("cents")
    if type(cents) is not int or not MIN_STAKE <= cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
    _unfrozen(c, uid); fs = fx_fees.fee_split(c, uid, cents, "game_exchange", "USD")
    app.post(c, uid, key, f"user:{uid}", f"game:{uid}", "USD", cents, "Game coins", legs=fs["legs"], after=fs["after"],
             check=lambda: None if invest._admin(c, uid) else features.check_transfer(c, uid, cents + fs["fee"]))
    return {"coins": coins(c, uid)}

def gm_sell(c, uid, d):
    key, cents = app.text(d, "key", 8, 64), d.get("cents")
    if type(cents) is not int or not 1 <= cents <= app.MAX_CENTS: raise app.Err("invalid_amount")
    _unfrozen(c, uid); fs = fx_fees.fee_split(c, uid, cents, "game_exchange", "USD", f"game:{uid}")  # fee comes out of what you cash out
    if cents - fs["fee"] < 1: raise app.Err("amount_too_small")
    app.post(c, uid, key, f"game:{uid}", f"user:{uid}", "USD", cents - fs["fee"], "Game coins to USD", legs=fs["legs"], after=fs["after"])
    return {"coins": coins(c, uid)}

# ---------- matches ----------
_COLS = "id,kind,p1,p2,stake,status,turn,state,winner,ver,deadline,created"
def _row(r): return None if not r else dict(zip(_COLS.split(","), r)) | {"state": json.loads(r[7])}
def _get(c, mid):
    if type(mid) is not int: raise app.Err("invalid_id")
    m = _row(c.execute(f"SELECT {_COLS} FROM gmatches WHERE id=?", (mid,)).fetchone())
    if not m: raise app.Err("not_found", 404)
    return m

def _save(c, m, state, turn, deadline, status="active"):
    """Optimistic update: two moves at the same moment can never both succeed."""
    if not c.execute("UPDATE gmatches SET state=?, turn=?, deadline=?, status=?, ver=ver+1, updated=? WHERE id=? AND ver=? AND status='active'",
                     (json.dumps(state, separators=(",", ":")), turn, deadline, status, time.time(), m["id"], m["ver"])).rowcount: raise app.Err("conflict", 409)
    m["ver"] += 1; m["state"], m["turn"], m["deadline"] = state, turn, deadline

def _pay(c, m, amounts, winner):
    """Pay the whole escrow out in one ledger posting, once."""
    items = [(u, a) for u, a in amounts.items() if a > 0]
    assert sum(a for _, a in items) == m["stake"] * 2
    def after(tid):
        if not c.execute("UPDATE gmatches SET status='done', winner=?, turn=NULL, deadline=NULL, ver=ver+1, updated=? WHERE id=? AND status='active'", (winner, time.time(), m["id"])).rowcount: raise app.Err("conflict", 409)
    (u0, a0), rest = items[0], items[1:]
    app.post(c, None, f"gm-{m['id']}-pay", f"gm:{m['id']}", f"game:{u0}", "USD", a0, f"Game {m['kind']} payout",
             legs=[(f"gm:{m['id']}", f"game:{u}", "USD", a) for u, a in rest], after=after)
    m["status"], m["winner"] = "done", winner

def _end(c, m, winner):  # winner None = draw: both get their stake back
    _pay(c, m, {winner: m["stake"] * 2} if winner else {m["p1"]: m["stake"], m["p2"]: m["stake"]}, winner)

def _lock(c, uid, m):
    app.post(c, uid, f"gm-{m['id']}-lock-{uid}", f"game:{uid}", f"gm:{m['id']}", "USD", m["stake"], f"Game {m['kind']} stake")

def gm_create(c, uid, d):
    kind, stake, key = d.get("kind"), d.get("stake"), app.text(d, "key", 8, 64)
    if kind not in KINDS: raise app.Err("invalid_trade")
    if type(stake) is not int or not MIN_STAKE <= stake <= MAX_STAKE: raise app.Err("invalid_amount")
    _approved(c, uid); _unfrozen(c, uid)
    if c.execute("SELECT COUNT(*) FROM gmatches WHERE p1=? AND status='open'", (uid,)).fetchone()[0] >= 3: raise app.Err("too_many_open", 409)
    now = time.time()
    mid = c.execute("INSERT INTO gmatches(kind,p1,stake,status,state,ver,created,updated) VALUES(?,?,?,'pending','{}',0,?,?) RETURNING id", (kind, uid, stake, now, now)).fetchone()[0]
    try: _lock(c, uid, {"id": mid, "kind": kind, "stake": stake})
    except BaseException:
        c.execute("DELETE FROM gmatches WHERE id=?", (mid,)); raise
    c.execute("UPDATE gmatches SET status='open' WHERE id=?", (mid,))
    return {"id": mid}

def _init(m):
    if m["kind"] == "auction":
        return {"bid": 0, "bidder": None, "step": max(1, m["stake"] // 100), "log": []}
    return {"balls": {str(b): p for b, p in pool.rack().items()}, "score": {str(m["p1"]): 0, str(m["p2"]): 0}, "hand": None, "shots": 0, "miss": {}, "last": None}

def gm_join(c, uid, d):
    m = _get(c, d.get("id"))
    if m["status"] != "open": raise app.Err("not_open", 409)
    if m["p1"] == uid: raise app.Err("self_transfer")
    _approved(c, uid); _unfrozen(c, uid)
    if not c.execute("UPDATE gmatches SET p2=?, status='joining' WHERE id=? AND status='open' AND p2 IS NULL", (uid, m["id"])).rowcount: raise app.Err("not_open", 409)
    try: _lock(c, uid, m)
    except BaseException:
        c.execute("UPDATE gmatches SET p2=NULL, status='open' WHERE id=?", (m["id"],)); raise
    m["p2"] = uid
    c.execute("UPDATE gmatches SET status='active', turn=?, state=?, deadline=?, ver=ver+1, updated=? WHERE id=?",
              (m["p1"], json.dumps(_init(m), separators=(",", ":")), time.time() + MOVE_SECS[m["kind"]], time.time(), m["id"]))
    return {"id": m["id"]}

def gm_cancel(c, uid, d):
    m = _get(c, d.get("id"))
    if m["p1"] != uid or m["status"] != "open": raise app.Err("not_open", 409)
    _cancel_open(c, m); return {"ok": True}

def _cancel_open(c, m):
    def after(tid):
        if not c.execute("UPDATE gmatches SET status='cancelled', updated=? WHERE id=? AND status='open'", (time.time(), m["id"])).rowcount: raise app.Err("not_open", 409)
    app.post(c, None, f"gm-{m['id']}-cancel", f"gm:{m['id']}", f"game:{m['p1']}", "USD", m["stake"], "Game cancel", after=after)

def _other(m, uid): return m["p2"] if uid == m["p1"] else m["p1"]

# ---------- Lelang Duel ----------
def _auction_pass(c, m, uid):
    """Whoever passes sells the pot to the other player at the last bid: the bidder takes the pot minus the bid, the one who passed gets the bid."""
    s = m["state"]
    if not s["bid"]: return _end(c, m, None)  # nobody ever bid: everybody gets their stake back
    pot, bid, w = m["stake"] * 2, s["bid"], s["bidder"]
    _pay(c, m, {w: pot - bid, _other(m, w): bid}, w if pot - bid > bid else (_other(m, w) if bid > pot - bid else None))

def au_bid(c, uid, d):
    m = _tick(c, _get(c, d.get("id")), uid)
    if m["status"] != "active" or m["turn"] != uid or m["kind"] != "auction": raise app.Err("not_your_turn", 409)
    b, s = d.get("bid"), m["state"]
    if type(b) is not int or b < s["bid"] + s["step"] or b > m["stake"] * 2: raise app.Err("invalid_bid")
    s["bid"], s["bidder"] = b, uid; s["log"] = (s["log"] + [[uid, b]])[-30:]
    _save(c, m, s, _other(m, uid), time.time() + MOVE_SECS["auction"]); return _view(c, m, uid)

def au_pass(c, uid, d):
    m = _tick(c, _get(c, d.get("id")), uid)
    if m["status"] != "active" or m["turn"] != uid or m["kind"] != "auction": raise app.Err("not_your_turn", 409)
    if not m["state"]["bid"]: raise app.Err("must_open")  # the first player has to open the bidding
    _auction_pass(c, m, uid); return _view(c, m, uid)

# ---------- Biliar ----------
def bl_place(c, uid, d):
    m = _tick(c, _get(c, d.get("id")), uid); s = m["state"]
    if m["status"] != "active" or m["turn"] != uid or m["kind"] != "pool": raise app.Err("not_your_turn", 409)
    if s["hand"] != uid: raise app.Err("invalid_trade")
    x, y = d.get("x"), d.get("y")
    if any(type(v) not in (int, float) or isinstance(v, bool) or not math.isfinite(v) for v in (x, y)): raise app.Err("invalid_price")
    balls = {int(b): p for b, p in s["balls"].items()}
    if not pool.free_spot(balls, float(x), float(y)): raise app.Err("invalid_price")
    s["balls"]["0"] = [round(float(x), 2), round(float(y), 2)]; s["hand"] = None
    _save(c, m, s, uid, m["deadline"]); return _view(c, m, uid)

def bl_shoot(c, uid, d):
    m = _tick(c, _get(c, d.get("id")), uid); s = m["state"]
    if m["status"] != "active" or m["turn"] != uid or m["kind"] != "pool": raise app.Err("not_your_turn", 409)
    ang, pw = d.get("angle"), d.get("power")
    if any(type(v) not in (int, float) or isinstance(v, bool) or not math.isfinite(v) for v in (ang, pw)) or not 0 < pw <= 1: raise app.Err("invalid_price")
    balls = {int(b): p for b, p in s["balls"].items()}
    after, frames, out = pool.simulate(balls, float(ang), float(pw))
    objs, scratch = [b for b in out if b != 0], 0 in out
    s["score"][str(uid)] += len(objs); s["shots"] += 1; s["miss"][str(uid)] = 0; s["hand"] = None
    s["balls"] = {str(b): p for b, p in after.items() if b != 0}
    me = s["score"][str(uid)]; left = [b for b in s["balls"]]
    s["balls"]["0"] = [pool.HEAD[0], pool.HEAD[1]] if scratch or 0 not in after else after[0]
    if scratch:  # the cue ball goes back to the head spot (or the nearest free spot) and the opponent may place it
        spot = next(((x, y) for x, y in [(pool.HEAD[0] + k * 24, pool.HEAD[1] + j * 24) for k in range(0, 8) for j in (0, 1, -1, 2, -2)]
                     if pool.free_spot({int(b): p for b, p in s["balls"].items() if b != "0"}, x, y)), pool.HEAD)
        s["balls"]["0"] = [spot[0], spot[1]]; s["hand"] = _other(m, uid)
    s["last"] = {"n": s["shots"], "by": uid, "frames": frames, "pocketed": out}
    nxt = uid if (objs and not scratch) else _other(m, uid)
    other = s["score"][str(_other(m, uid))]
    if me >= WIN_SCORE or other >= WIN_SCORE or not left:
        winner = uid if me > other else _other(m, uid) if other > me else None
        _save_then_end(c, m, s, winner)
    elif s["shots"] >= MAX_SHOTS: _save_then_end(c, m, s, uid if me > other else _other(m, uid) if other > me else None)
    else: _save(c, m, s, nxt, time.time() + MOVE_SECS["pool"])
    return _view(c, m, uid, seen=0)

def _save_then_end(c, m, s, winner):
    _save(c, m, s, m["turn"], None); _end(c, m, winner)

def gm_forfeit(c, uid, d):
    m = _get(c, d.get("id"))
    if uid not in (m["p1"], m["p2"]): raise app.Err("forbidden", 403)
    if m["status"] != "active": raise app.Err("not_open", 409)
    _end(c, m, _other(m, uid)); return _view(c, m, uid)

def _tick(c, m, uid=None):
    """Lazy clock: an expired turn is resolved the first time anybody looks at the match."""
    now = time.time()
    if m["status"] == "open" and now - m["created"] > OPEN_SECS: _cancel_open(c, m); m["status"] = "cancelled"
    elif m["status"] == "active" and m["deadline"] and now > m["deadline"]:
        who = m["turn"]; s = m["state"]
        try:
            if m["kind"] == "auction":
                _auction_pass(c, m, who)  # time ran out = pass (no bid yet = draw)
            else:
                k = str(who); s["miss"][k] = s["miss"].get(k, 0) + 1
                if s["miss"][k] >= 3: _end(c, m, _other(m, who))
                else:
                    if s["hand"] == _other(m, who): s["hand"] = None
                    _save(c, m, s, _other(m, who), now + MOVE_SECS["pool"])
        except app.Err: pass
        m.update(_get(c, m["id"]))
    return m

def _name(c, uid):
    r = c.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone(); return r[0] if r else f"#{uid}"

def _view(c, m, uid, seen=None):
    s = dict(m["state"])
    last = s.pop("last", None) if m["kind"] == "pool" else None
    if last and (seen is None or last["n"] <= seen): last = {"n": last["n"], "by": last["by"], "pocketed": last["pocketed"]}
    v = {"id": m["id"], "kind": m["kind"], "stake": m["stake"], "status": m["status"], "turn": m["turn"], "winner": m["winner"], "deadline": m["deadline"], "me": uid,
         "p1": {"id": m["p1"], "name": _name(c, m["p1"])}, "p2": m["p2"] and {"id": m["p2"], "name": _name(c, m["p2"])}, "state": s, "server_time": time.time()}
    if last: v["last"] = last
    v["coins"] = coins(c, uid)
    return v

def gm_state(c, uid, d):
    m = _tick(c, _get(c, d.get("id")), uid)
    if uid not in (m["p1"], m["p2"]): raise app.Err("forbidden", 403)
    return _view(c, m, uid, seen=d.get("seen") if type(d.get("seen")) is int else -1)

def gm_list(c, uid, d):
    now = time.time()
    for r in c.execute("SELECT id FROM gmatches WHERE status='open' AND created<?", (now - OPEN_SECS,)).fetchall():
        try: _tick(c, _get(c, r[0]))
        except app.Err: pass
    for r in c.execute("SELECT id FROM gmatches WHERE status='active' AND deadline<? AND (p1=? OR p2=?)", (now, uid, uid)).fetchall():
        try: _tick(c, _get(c, r[0]))
        except app.Err: pass
    kind = d.get("kind") if d.get("kind") in KINDS else None
    q = "SELECT id,kind,stake,p1 FROM gmatches WHERE status='open' AND p1<>?" + (" AND kind=?" if kind else "") + " ORDER BY id DESC LIMIT 20"
    open_ = [{"id": r[0], "kind": r[1], "stake": r[2], "by": _name(c, r[3])} for r in c.execute(q, (uid, kind) if kind else (uid,)).fetchall()]
    mine = [{"id": r[0], "kind": r[1], "stake": r[2], "status": r[3], "winner": r[4], "vs": _name(c, r[6] if r[5] == uid else r[5]) if r[6] and r[5] else None}
            for r in c.execute("SELECT id,kind,stake,status,winner,p1,p2 FROM gmatches WHERE (p1=? OR p2=?) AND status<>'pending' ORDER BY id DESC LIMIT 12", (uid, uid)).fetchall()]
    return {"open": open_, "mine": mine, "coins": coins(c, uid)}

ACTIONS = {f.__name__: f for f in (gm_wallet, gm_buy, gm_sell, gm_create, gm_join, gm_cancel, gm_state, gm_list, gm_forfeit, au_bid, au_pass, bl_place, bl_shoot)}
