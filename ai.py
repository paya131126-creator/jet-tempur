"""AI assistant (Google Gemini). The key stays on the server: GEMINI_API_KEY."""
import json, os, time, urllib.error, urllib.request
import app, features

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_use(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, created REAL NOT NULL);
"""
LIMIT_PER_HOUR = 20
MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-2.5-flash", "gemini-2.0-flash"]  # tried in order when one is not found
WORKING = []
SYSTEM = """You are the help assistant inside TIMOR PAY, a SANDBOX app from Timor-Leste. All money is test money, nothing is real.
Reply in the user's language (Tetum, Portuguese, Indonesian or English). Be short and clear.
What the app has: internal transfers and payment links with QR; a market with categories, courier delivery, private chat and video call; investing with Spot (buy and sell coins and stocks),
Crypto Lokal (ten made-up Timor coins; their price only moves when real users buy or sell, bots are labelled Bot SIM and never move the price, each coin has an internal address to send and receive and a converter between local coins),
Futures (long or short, leverage, take profit and stop loss, isolated margin with add-margin, and funding every 8 hours; local coins have their own futures price),
Earn, spot Margin (borrowed USD, interest 0.03% per day, liquidation at a 90% loss of margin), Grid bot (a simulated buy-low sell-high strategy between two prices, Spot or Futures),
a Total assets page, and two-player games (auction duel and billiards) played with game coins that are bought with USD.
Money sits in separate wallets: Spot (main), Futures, Earn and Margin. The user moves money between them with "Pindah osan entre saldo" on the Market page (no fee) before using Futures, Earn or Margin.
Every transaction pays a 0.11% fee (the admin pays none). The daily send limit is 500 USD. Buying, delivering and sending money need an approved identity check (Profile page).
Orders: money is held until delivery; the buyer gives the delivery code only after receiving and checking the item; either side can report a problem and an admin decides.
Deposits, withdrawals, cards, bank and real currency exchange are not available. Trading advice: give general education only, never tell someone what to buy or sell.
You cannot see accounts or perform actions. Never ask for passwords, codes or ID numbers."""

def ask(c, uid, d):
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key: raise app.Err("ai_not_configured", 503)
    if not features.is_admin(c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0]) and features.profile(c, uid)["status"] != "approved": raise app.Err("kyc_required", 403)  # adults only; the admin may always use it
    question = app.text(d, "question", 2, 1000)
    used = c.execute("SELECT COUNT(*) FROM ai_use WHERE user_id=? AND created>?", (uid, time.time() - 3600)).fetchone()[0]
    if used >= LIMIT_PER_HOUR: raise app.Err("ai_limit", 429)
    c.execute("INSERT INTO ai_use(user_id,created) VALUES(?,?)", (uid, time.time()))
    return {"answer": call(c, {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": [{"text": question}]}]})["text"][:4000]}

def call(c, body):
    """One Gemini request with model fallback. Returns {"text": ..., "content": <model turn>, "calls": [functionCall, ...]}."""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key: raise app.Err("ai_not_configured", 503)
    chosen = os.environ.get("GEMINI_MODEL", "").strip()
    models = ([chosen] if chosen else []) + [m for m in MODELS if m != chosen]
    if WORKING and WORKING[0] in models: models.remove(WORKING[0]); models.insert(0, WORKING[0])  # the model that worked last time goes first
    code = "ai_unavailable"
    for model in models:
        request = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(request, timeout=40) as r:
                data = json.load(r)
            content = data["candidates"][0]["content"]
            parts = content.get("parts", [])
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if text or calls:
                WORKING[:] = [model]
                return {"text": text, "content": content, "calls": calls}
            print("AI error: empty answer, model:", model)
        except urllib.error.HTTPError as e:
            try: why = json.load(e).get("error", {}).get("message", "")[:200]
            except (OSError, ValueError, AttributeError): why = ""
            print("AI error:", e.code, why, "model:", model)  # never log the key or the question
            code = {400: "ai_bad_request", 401: "ai_key_rejected", 403: "ai_key_rejected", 404: "ai_model_missing", 429: "ai_quota"}.get(e.code, "ai_unavailable")
            if code in ("ai_key_rejected", "ai_quota"): break  # another model will not fix a bad key or a used-up quota
        except (OSError, ValueError, KeyError, IndexError) as e:
            print("AI error:", type(e).__name__, "model:", model)
    raise app.Err(code, 502)
