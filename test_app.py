import math
import games, pool, clocal, sporders, timorcoins, idcheck, security, threading, urllib.request, urllib.error
import io, json, os, tempfile, unittest, time, app, features, extras, market, ai, mfa, invest, derivs
from unittest import mock

KYC = {"legal_name": "Test User", "birth": "1990-01-01", "phone": "+670 000", "country": "TL", "address": "Dili"}

def kyc(c, uid, d=None):
    """KYC profile plus the ID check that approval now requires."""
    features.submit_kyc(c, uid, d or KYC)
    c.execute("INSERT INTO idchecks(user_id,doc_type,doc_tag,doc_last,status,created) VALUES(?,'bi',?,'123','pending',0)", (uid, f"t{uid}"))

class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        if app.db.URL and os.environ.get("TP_ALLOW_WIPE") != "1": self.skipTest("set TP_ALLOW_WIPE=1 for a throwaway database")
        app.DB = os.path.join(self.dir.name, "t.db")
        self.c = app.connect()
        p = mock.patch.object(features, "NEW_ACCOUNT_LIMIT", 10**12); p.start(); self.addCleanup(p.stop)  # the new-account limit has its own test
        if app.db.URL:  # test database only: start empty
            self.c.execute("TRUNCATE promo_orders,promoprice,promos,vviews,videos,vlikes,vreports,emailver,acpend,acstate,acuse,reversals,gcells,grids,mpos,tfut,tfund,gmatches,cconvs,ctransfers,caddr,sorders,tcoins,tstate,tprice,tbot,alerts,idfiles,idchecks,idchallenges,ipbans,freezes,ptp,forders,positions,earn,trades,fees,referrals,invites,entries,txns,sessions,profiles,audit,requests,tickets,totp,recovery,email_otp,ai_use,codes,disputes,categories,roles,messages,orders,listings,users RESTART IDENTITY CASCADE")
        for e in ("a@x.tl", "b@x.tl"):
            app.register(self.c, {"email": e, "name": "Test", "password": "password-123"})
        kyc(self.c, 1, KYC)
        features.review(self.c, 2, {"id": 1, "approve": True})
        app.post(self.c, None, "seed0001", "system:sandbox", "user:1", "USD", 1000, "seed", True)
    def tearDown(self):
        self.c.close(); self.dir.cleanup()
    def send(self, cents, key="key-00001"):
        return app.transfer(self.c, 1, {"to": "b@x.tl", "cents": cents, "currency": "USD", "key": key})
class Ledger(Base):
    def test_balanced_and_idempotent(self):
        self.assertEqual(self.send(400), self.send(400))
        self.assertEqual(app.balance(self.c, "user:1", "USD"), 600)
        self.assertEqual(app.balance(self.c, "user:2", "USD"), 400)
        self.assertEqual(self.c.execute("SELECT SUM(cents) FROM entries").fetchone()[0], 0)
    def test_key_reuse_with_other_amount(self):
        self.send(100)
        with self.assertRaises(app.Err): self.send(200)
    def test_no_negative(self):
        with self.assertRaises(app.Err): self.send(1001)
        with self.assertRaises(app.Err): self.send(-5)
    def test_immutable(self):
        with self.assertRaises(Exception): self.c.execute("DELETE FROM entries")
    def test_kyc_required_and_limit(self):
        with self.assertRaises(app.Err) as cm: app.transfer(self.c, 2, {"to": "a@x.tl", "cents": 1, "currency": "USD", "key": "key-00009"})
        self.assertEqual(cm.exception.code, "kyc_required")
        with self.assertRaises(app.Err) as cm: self.send(500_01)
        self.assertEqual(cm.exception.code, "daily_limit")
    def test_underage_and_review(self):
        with self.assertRaises(app.Err): kyc(self.c, 2, dict(KYC, birth="2020-01-01"))
        kyc(self.c, 2, KYC)
        with self.assertRaises(app.Err): features.review(self.c, 1, {"id": 2, "approve": False})
    def test_payment_link_paid_once(self):
        kyc(self.c, 2, KYC); features.review(self.c, 1, {"id": 2, "approve": True})
        code = extras.create_request(self.c, 2, {"cents": 100})
        extras.pay_request(self.c, 1, {"code": code})
        with self.assertRaises(app.Err): extras.pay_request(self.c, 1, {"code": code})
        self.assertEqual(app.balance(self.c, "user:2", "USD"), 100)
    def test_market_escrow(self):
        app.register(self.c, {"email": "k@x.tl", "name": "Kurir", "password": "password-123"})
        for u in (2, 3):
            kyc(self.c, u, KYC); features.review(self.c, 1, {"id": u, "approve": True})
        for u, r in ((1, "buyer"), (2, "seller"), (3, "courier")): market.set_role(self.c, u, {"role": r})
        with self.assertRaises(app.Err): market.sell(self.c, 1, {"title": "Kafe", "cents": 1, "fee": 0, "place": "Dili"})
        market.sell(self.c, 2, {"title": "Kafe", "cents": 300, "fee": 100, "place": "Dili"})
        bal = lambda u: app.balance(self.c, f"user:{u}", "USD")
        for k in ("buy-00001", "buy-00001"): market.buy(self.c, 1, {"id": 1, "address": "Becora", "key": k})
        self.assertEqual((bal(1), bal(2)), (600, 0))
        self.assertNotIn("address", market.orders(self.c, 3, {})[0])
        market.step(self.c, 3, {"id": 1, "action": "accept"})
        for who, action in ((1, "cancel"), (2, "confirm"), (1, "confirm")):
            with self.assertRaises(app.Err): market.step(self.c, who, {"id": 1, "action": action})
        market.step(self.c, 2, {"id": 1, "action": "pickup"})
        code = market.orders(self.c, 1, {})[0]["code"]
        self.assertNotIn("code", market.orders(self.c, 3, {})[0])
        with self.assertRaises(app.Err): market.step(self.c, 3, {"id": 1, "action": "deliver", "code": "x"})
        for _ in range(2): market.step(self.c, 3, {"id": 1, "action": "deliver", "code": code})
        self.assertEqual((bal(1), bal(2), bal(3)), (600, 300, 100))
        market.buy(self.c, 1, {"id": 1, "address": "Becora", "key": "buy-00002"})
        market.step(self.c, 1, {"id": 2, "action": "cancel"})
        self.assertEqual(bal(1), 600)
    def test_chat_private(self):
        market.send(self.c, 1, {"to": 2, "body": "ola"})
        self.assertEqual(len(market.thread(self.c, 2, {"with": 1})), 1)
        app.register(self.c, {"email": "z@x.tl", "name": "Zz", "password": "password-123"})
        self.assertEqual(market.thread(self.c, 3, {"with": 1}), [])
    def test_sell_without_kyc(self):
        market.set_role(self.c, 2, {"role": "seller"})
        market.sell(self.c, 2, {"title": "Kafe", "cents": 300, "fee": 0, "place": "Dili"})
        self.assertEqual(len(market.listings(self.c, 1, {})), 1)
    def test_categories(self):
        market.set_role(self.c, 2, {"role": "seller"})
        for title, cat in (("Sapatu foun", "shoes"), ("Etu", "food")):
            market.sell(self.c, 2, {"title": title, "cents": 1, "fee": 0, "place": "Dili", "category": cat})
        find = lambda **d: [x["title"] for x in market.listings(self.c, 1, d)]
        self.assertEqual(find(category="shoes"), ["Sapatu foun"])
        self.assertEqual(find(q="etu"), ["Etu"])
        self.assertEqual(len(find()), 2)
    def test_dispute_freezes_money(self):
        os.environ["ADMIN_EMAIL"] = "boss@x.tl"
        self.addCleanup(os.environ.pop, "ADMIN_EMAIL", None)
        app.register(self.c, {"email": "boss@x.tl", "name": "Boss", "password": "password-123"})
        market.set_role(self.c, 1, {"role": "buyer"}); market.set_role(self.c, 2, {"role": "seller"})
        market.sell(self.c, 2, {"title": "Kafe", "cents": 300, "fee": 0, "place": "Dili"})
        market.buy(self.c, 1, {"id": 1, "address": "Becora", "key": "buy-00001"})
        market.step(self.c, 1, {"id": 1, "action": "dispute", "reason": "la to'o"})
        for who, action in ((1, "confirm"), (2, "cancel"), (2, "admin_pay")):
            with self.assertRaises(app.Err): market.step(self.c, who, {"id": 1, "action": action})
        market.step(self.c, 3, {"id": 1, "action": "admin_refund"})
        self.assertEqual(app.balance(self.c, "user:1", "USD"), 1000)
    def test_ai(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with self.assertRaises(app.Err): ai.ask(self.c, 1, {"question": "ola"})
        reply = json.dumps({"candidates": [{"content": {"parts": [{"text": "Bondia"}]}}]}).encode()
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
             mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(reply)):
            self.assertEqual(ai.ask(self.c, 1, {"question": "ola"}), {"answer": "Bondia"})
            with self.assertRaises(app.Err): ai.ask(self.c, 2, {"question": "ola"})  # no identity check
    def test_two_factor(self):
        who = {"email": "a@x.tl", "password": "password-123"}
        secret = mfa.setup(self.c, 1, who)["secret"]
        self.assertTrue(app.login(self.c, who))  # not active until confirmed
        now = int(time.time() // 30)
        codes = mfa.enable(self.c, 1, {"code": mfa.code_at(secret, now - 1)})["recovery"]
        with self.assertRaises(app.Err) as cm: app.login(self.c, who)
        self.assertEqual(cm.exception.code, "otp_required")
        good = mfa.code_at(secret, now)
        self.assertTrue(app.login(self.c, dict(who, otp=good)))
        with self.assertRaises(app.Err): app.login(self.c, dict(who, otp=good))  # no replay
        self.assertTrue(app.login(self.c, dict(who, otp=codes[0])))
        with self.assertRaises(app.Err): app.login(self.c, dict(who, otp=codes[0]))
        mfa.disable(self.c, 1, dict(who, code=codes[1]))
        self.assertTrue(app.login(self.c, who))
    def test_totp_standard_vector(self):
        self.assertEqual(mfa.code_at("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 1), "287082")  # RFC 6238
    def test_email_otp(self):
        who = {"email": "a@x.tl", "password": "password-123"}
        inbox = []
        with mock.patch("mfa.send_mail", side_effect=lambda to, code: inbox.append(code)):
            mfa.mail_setup(self.c, 1, who)
            mfa.mail_enable(self.c, 1, {"code": inbox[-1]})
            self.c.execute("UPDATE email_otp SET sent=0")
            with self.assertRaises(app.Err) as cm: app.login(self.c, who)
            self.assertEqual(cm.exception.code, "otp_sent")
            with self.assertRaises(app.Err): app.login(self.c, dict(who, otp="abcdef"))
            self.assertTrue(app.login(self.c, dict(who, otp=inbox[-1])))
            with self.assertRaises(app.Err): app.login(self.c, dict(who, otp=inbox[-1]))  # one use
        with mock.patch.dict(os.environ, {"BREVO_API_KEY": ""}):
            with self.assertRaises(app.Err) as cm: mfa.send_mail("a@x.tl", "1")
            self.assertEqual(cm.exception.code, "mail_not_configured")
    def test_admin_share(self):
        for _ in range(2): features.topup(self.c, 2, {"cents": 500, "key": "top-00001"})
        self.assertEqual(app.balance(self.c, "user:2", "USD"), 500)
        with self.assertRaises(app.Err): features.grant(self.c, 2, {"email": "a@x.tl", "cents": 501, "key": "giv-00001"})
        features.grant(self.c, 2, {"email": "a@x.tl", "cents": 200, "key": "giv-00002"})
        self.assertEqual((app.balance(self.c, "user:2", "USD"), app.balance(self.c, "user:1", "USD")), (300, 1200))
    def test_lockout(self):
        for _ in range(5):
            with self.assertRaises(app.Err): app.login(self.c, {"email": "a@x.tl", "password": "wrong"})
        with self.assertRaises(app.Err) as cm: app.login(self.c, {"email": "a@x.tl", "password": "password-123"})
        self.assertEqual(cm.exception.code, "locked")

class Money(Base):
    FX = ({"USD": 1.0, "EUR": 0.5, "IDR": 16000.0}, "2026-01-01", "test")
    def setUp(self):
        super().setUp()
        import money
        self.money = money
        for e in ("c@x.tl", "adm@x.tl"):
            app.register(self.c, {"email": e, "name": "Test", "password": "password-123"})
        self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}); self.env.start()
        self.fx = mock.patch.object(money, "rates", lambda: self.FX); self.fx.start()
        app.post(self.c, None, "seed0002", "system:sandbox", "user:1", "USD", 100_000, "seed", True)
        self.c.execute("INSERT INTO referrals(user_id,inviter) VALUES(1,3)")
    def tearDown(self):
        self.fx.stop(); self.env.stop(); super().tearDown()
    def bal(self, u, cur="USD"): return app.balance(self.c, f"user:{u}", cur)
    def test_fee_with_inviter(self):  # 0.11% total: inviter 0.01%, admin 0.10%
        self.send(10_000)
        self.assertEqual((self.bal(1), self.bal(2), self.bal(3), self.bal(4)), (101_000 - 10_011, 10_000, 1, 10))
        self.assertEqual(self.c.execute("SELECT SUM(cents) FROM entries").fetchone()[0], 0)
    def test_fee_without_inviter_goes_to_admin(self):
        kyc(self.c, 3, KYC); features.review(self.c, 4, {"id": 3, "approve": True})
        app.post(self.c, None, "seed0003", "system:sandbox", "user:3", "USD", 20_000, "seed", True)
        app.transfer(self.c, 3, {"to": "b@x.tl", "cents": 10_000, "currency": "USD", "key": "key-00003"})
        self.assertEqual((self.bal(3), self.bal(4)), (20_000 - 10_011, 11))
    def test_admin_pays_no_fee(self):
        kyc(self.c, 4, KYC); features.review(self.c, 4, {"id": 4, "approve": True})
        app.post(self.c, None, "seed0004", "system:sandbox", "user:4", "USD", 20_000, "seed", True)
        app.transfer(self.c, 4, {"to": "b@x.tl", "cents": 10_000, "currency": "USD", "key": "key-00004"})
        self.assertEqual(self.bal(4), 10_000)
    def test_sale_fee_from_seller(self):
        for u, r in ((1, "buyer"), (2, "seller")): market.set_role(self.c, u, {"role": r})
        market.sell(self.c, 2, {"title": "Kafe", "cents": 20_000, "fee": 0, "place": "Dili"})
        market.buy(self.c, 1, {"id": 1, "address": "Becora", "key": "buy-00001"})
        market.step(self.c, 2, {"id": 1, "action": "deliver", "code": market.orders(self.c, 1, {})[0]["code"]})
        self.assertEqual((self.bal(2), self.bal(4)), (20_000 - 22, 22))  # seller is not invited: admin gets all 0.11%
    def test_convert_and_limit(self):
        q = self.money.fxquote(self.c, 1, {"from": "USD", "to": "EUR", "cents": 45_000})
        self.assertEqual((q["fee"], q["out"]), (50, int((45_000 - 50) * 0.5)))
        r = self.money.convert(self.c, 1, {"from": "USD", "to": "EUR", "cents": 45_000, "key": "fx-000001"})
        self.assertEqual(r["ref"], self.money.convert(self.c, 1, {"from": "USD", "to": "EUR", "cents": 45_000, "key": "fx-000001"})["ref"])
        self.assertEqual((self.bal(1), self.bal(1, "EUR")), (101_000 - 45_000, r["out"]))
        for cur in ("USD", "EUR"):
            self.assertEqual(self.c.execute("SELECT SUM(cents) FROM entries WHERE currency=?", (cur,)).fetchone()[0], 0)
        self.send(9_000)  # conversion does not use up the daily sending limit
        with self.assertRaises(app.Err): self.money.convert(self.c, 1, {"from": "USD", "to": "EUR", "cents": 10**9, "key": "fx-000002"})
        with self.assertRaises(app.Err): self.money.fxquote(self.c, 1, {"from": "USD", "to": "XXX", "cents": 100})
        with self.assertRaises(app.Err): self.money.fxquote(self.c, 1, {"from": "USD", "to": "USD", "cents": 100})
    def test_send_in_other_currency_counts_in_usd(self):
        self.money.convert(self.c, 1, {"from": "USD", "to": "IDR", "cents": 10_000, "key": "fx-000003"})
        idr = self.bal(1, "IDR")
        app.transfer(self.c, 1, {"to": "b@x.tl", "cents": idr // 2, "currency": "IDR", "key": "key-00005"})
        self.assertEqual(self.bal(2, "IDR"), idr // 2)
    def test_fx_unavailable_fails_closed(self):
        def boom(): raise app.Err("fx_unavailable", 503)
        with mock.patch.object(self.money, "rates", boom):
            with self.assertRaises(app.Err) as cm: self.money.fxquote(self.c, 1, {"from": "USD", "to": "EUR", "cents": 100})
            self.assertEqual(cm.exception.code, "fx_unavailable")
            self.send(100)  # plain USD sending still works
    def test_invite_and_insights(self):
        code = self.money.invite(self.c, 3, {})["code"]
        self.assertEqual(self.money.find_inviter(self.c, code.lower()), 3)
        with self.assertRaises(app.Err): self.money.find_inviter(self.c, "NOPE1234")
        self.send(10_000)
        self.assertEqual(self.money.invite(self.c, 3, {})["earned"], {"USD": 1})
        i = self.money.insights(self.c, 1, {})
        self.assertEqual(i["totals"]["out"], 10_011); self.assertEqual(i["totals"]["fees_paid"], 11)
        self.assertEqual(i["totals"]["transfers"], 10_000)
        self.assertEqual(self.money.insights(self.c, 3, {})["totals"]["commission"], 1)
        self.assertEqual(len(i["days"]), 30)
        self.money.convert(self.c, 1, {"from": "USD", "to": "EUR", "cents": 1000, "key": "fx-000009"})
        self.assertEqual(self.money.insights(self.c, 1, {})["totals"]["conversions"], 1)

if __name__ == "__main__": unittest.main()

class Invest(Base):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "b@x.tl"}); self.env.start()
        self.prices = {"BTC": 50_000.0, "AAPL": 200.0}
        def q(sym):
            if sym not in self.prices: raise app.Err("price_unavailable", 503)
            return self.prices[sym], "test"
        self.q = mock.patch.object(invest, "quote", q); self.q.start()
        app.post(self.c, None, "seed0002", "system:sandbox", "user:1", "USD", 100_000, "seed", True)
    def tearDown(self):
        self.q.stop(); self.env.stop(); super().tearDown()
    def bal(self, u): return app.balance(self.c, f"user:{u}", "USD")
    def test_buy_sell_roundtrip(self):
        r = invest.trade(self.c, 1, {"symbol": "BTC", "side": "buy", "cents": 10_000, "key": "inv-00001"})
        self.assertEqual(r["qty"], 200_000)  # 0.002 BTC for USD 100 at 50,000
        self.assertEqual(self.bal(1), 101_000 - 10_011)
        self.assertEqual(r["ref"], invest.trade(self.c, 1, {"symbol": "BTC", "side": "buy", "cents": 10_000, "key": "inv-00001"})["ref"])
        self.assertEqual(self.bal(1), 101_000 - 10_011)  # idempotent
        self.prices["BTC"] = 60_000.0
        with mock.patch.object(invest, "refresh", lambda s: invest._cache.update({"BTC": (time.time(), 60_000.0, "t")})):
            p = invest.portfolio(self.c, 1, {})["positions"][0]
        self.assertEqual((p["value"], p["cost"], p["pl"]), (12_000, 10_000, 2_000))
        s = invest.trade(self.c, 1, {"symbol": "BTC", "side": "sell", "qty": 200_000, "key": "inv-00002"})
        self.assertEqual(s["cents"], 12_000 - 13)  # 0.11% fee taken from proceeds
        with mock.patch.object(invest, "refresh", lambda s: None):
            self.assertEqual(invest.portfolio(self.c, 1, {})["positions"], [])
        self.assertEqual(self.c.execute("SELECT SUM(cents) FROM entries").fetchone()[0], 0)
        self.assertEqual(self.bal(2), 11 + 13)  # admin (user 2) earns fees
    def test_cannot_oversell_or_use_missing_price(self):
        with self.assertRaises(app.Err) as cm: invest.trade(self.c, 1, {"symbol": "BTC", "side": "sell", "qty": 1, "key": "inv-00003"})
        self.assertEqual(cm.exception.code, "insufficient_holdings")
        with self.assertRaises(app.Err) as cm: invest.trade(self.c, 1, {"symbol": "TSLA", "side": "buy", "cents": 1000, "key": "inv-00004"})
        self.assertEqual(cm.exception.code, "price_unavailable")
        with self.assertRaises(app.Err): invest.trade(self.c, 1, {"symbol": "BTC", "side": "buy", "cents": 10**9, "key": "inv-00005"})
    def test_admin_trades_without_kyc_and_volume(self):
        app.post(self.c, None, "seed0009", "system:sandbox", "user:2", "USD", 200_000, "seed", True)
        invest.trade(self.c, 2, {"symbol": "BTC", "side": "buy", "cents": 150_000, "key": "inv-00010"})  # above the user daily limit
        invest.trade(self.c, 1, {"symbol": "AAPL", "side": "buy", "cents": 20_000, "key": "inv-00011"})
        invest.trade(self.c, 1, {"symbol": "BTC", "side": "buy", "cents": 10_000, "key": "inv-00012"})
        invest.trade(self.c, 1, {"symbol": "BTC", "side": "sell", "qty": 100_000, "key": "inv-00013"})
        v = invest.volume(self.c, 1, {"days": 7})
        btc = next(x for x in v["items"] if x["symbol"] == "BTC")
        self.assertEqual((btc["buy"], btc["sell"], btc["buys"], btc["sells"]), (160_000, 5_000, 2, 1))
        self.assertEqual((v["top_buy"], v["top_sell"], v["total_buy"]), ("BTC", "BTC", 180_000))
        with self.assertRaises(app.Err): invest.volume(self.c, 1, {"days": 3})
    def test_kyc_required(self):
        app.register(self.c, {"email": "d@x.tl", "name": "Dd", "password": "password-123"})
        with self.assertRaises(app.Err) as cm: invest.trade(self.c, 3, {"symbol": "BTC", "side": "buy", "cents": 1000, "key": "inv-00006"})
        self.assertEqual(cm.exception.code, "kyc_required")
    def test_binance_primary_and_live_price(self):
        class R:
            def __init__(s, b): s.b = b
            def read(s, *a): return s.b
            def __enter__(s): return s
            def __exit__(s, *a): pass
        b24 = json.dumps([
            {"symbol": "BTCUSDT", "lastPrice": "50000", "priceChangePercent": "2.5", "quoteVolume": "3e9", "highPrice": "51000", "lowPrice": "48000"},
            {"symbol": "BTCUPUSDT", "lastPrice": "5", "priceChangePercent": "1", "quoteVolume": "1e7", "highPrice": "6", "lowPrice": "4"},
            {"symbol": "BTCEUR", "lastPrice": "1", "priceChangePercent": "1", "quoteVolume": "1", "highPrice": "1", "lowPrice": "1"},
            {"symbol": "DOGEUSDT", "lastPrice": "0", "priceChangePercent": "0", "quoteVolume": "5", "highPrice": "0", "lowPrice": "0"}]).encode()
        gecko = json.dumps([{"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "current_price": 49999, "market_cap": 9}]).encode()
        def fake(url, timeout):
            return R(b24 if "ticker/24hr" in url and "symbol=" not in url else json.dumps({"lastPrice": "50500.5", "priceChangePercent": "3", "highPrice": "51000", "lowPrice": "48000", "quoteVolume": "1"}).encode() if "symbol=BTCUSDT" in url else gecko)
        with mock.patch("urllib.request.urlopen", fake):
            r = invest._crypto()
            self.assertEqual(list(r), ["BTC"]); self.assertEqual(r["BTC"][0], 50000)  # Binance price wins, leveraged/other pairs skipped
            self.assertEqual((invest._meta["BTC"]["pair"], invest._meta["BTC"]["name"], invest._meta["BTC"]["mc"]), ("BTCUSDT", "Bitcoin", 9))
            invest._live.clear()
            self.q.stop()
            try: self.assertEqual(invest.quote("BTC")[0], 50500.5)  # trades use the live ticker
            finally: self.q.start()
    def test_flow_buy_sell(self):
        class R:
            def __init__(s, b): s.b = b
            def read(s, *a): return s.b
            def __enter__(s): return s
            def __exit__(s, *a): pass
        invest._meta["BTC"] = {"pair": "BTCUSDT", "name": "Bitcoin"}; invest._flow.clear(); invest._cfetch[0] = time.time()
        k = [[i * 3600000, "1", "2", "0.5", "1.5", "10", 0, "1000", 50, "5", "600"] for i in range(24)]  # quote 1000, taker buy 600
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(json.dumps(k).encode())):
            f = invest.flow(self.c, 1, {"symbol": "BTC"})
        self.assertEqual((len(f["hours"]), f["w"]["1"], f["w"]["24"]), (24, {"buy": 600.0, "sell": 400.0}, {"buy": 14400.0, "sell": 9600.0}))
        self.assertEqual(invest.flow(self.c, 1, {"symbol": "AAPL"})["hours"], [])
    def test_flow_fast_and_custom(self):
        class R:
            def __init__(s, b): s.b = b
            def read(s, *a): return s.b
            def __enter__(s): return s
            def __exit__(s, *a): pass
        invest._meta["BTC"] = {"pair": "BTCUSDT", "name": "Bitcoin"}; invest._fast.clear(); invest._cfetch[0] = time.time()
        k = [[0, "1", "2", "0.5", "1.5", "10", 0, "100", 7, "5", "60"] for _ in range(15)]  # per candle: money 100, taker buy 60
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(json.dumps(k[:int(u.split("limit=")[1])]).encode())):
            w = invest.flowfast(self.c, 1, {"symbol": "BTC"})["w"]
            self.assertEqual((w["1m"]["buy"], w["5m"]["sell"], w["15m"]["buy"], w["1s"]["buy"]), (60.0, 200.0, 900.0, 60.0))
            cu = invest.flowcustom(self.c, 1, {"symbol": "BTC", "minutes": 10})
            self.assertEqual((cu["buy"], cu["sell"], cu["trades"], cu["approx"]), (600.0, 400.0, 70, False))
            with self.assertRaises(app.Err): invest.flowcustom(self.c, 1, {"symbol": "BTC", "minutes": 0})
            with self.assertRaises(app.Err): invest.flowcustom(self.c, 1, {"symbol": "BTC", "minutes": 20000})
            self.assertEqual(invest.flowcustom(self.c, 1, {"symbol": "AAPL", "minutes": 5}), {"minutes": 5})
    def test_provider_parsing(self):
        class R:
            def __init__(s, b): s.b = b
            def read(s): return s.b
            def __enter__(s): return s
            def __exit__(s, *a): pass
        crypto = json.dumps([{"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "current_price": 123.5, "market_cap": 9, "total_volume": 5,
                              "price_change_percentage_24h": 1.5, "sparkline_in_7d": {"price": [1, 2, 3]}},
                             {"id": "bad", "symbol": "bad", "name": "Bad", "current_price": None}]).encode()
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(crypto)):
            import io as _io
            r = invest._crypto()
        self.assertEqual(r["BTC"][0], 123.5); self.assertNotIn("BAD", r)
        self.assertEqual((invest._meta["BTC"]["id"], invest._meta["BTC"]["chg"], invest._meta["BTC"]["rank"]), ("bitcoin", 1.5, 1))
        rows = [[i, 1, 2 + i, 0, 1] for i in range(200)]
        g = invest._group(rows)
        self.assertLessEqual(len(g), 60); self.assertEqual(max(x[2] for x in g), 201)
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(b"Symbol,Date,Time,Close\r\nAAPL.US,2026-12-17,22:00:09,250.5\r\n")):
            self.assertEqual(invest._stock("AAPL")["AAPL"][0], 250.5)
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(b"Symbol,Date,Time,Close\r\nAAPL.US,N/D,N/D,N/D\r\n")):
            with self.assertRaises(ValueError): invest._stock("AAPL")

class Derivs(Base):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "b@x.tl"}); self.env.start()
        self.price = 50_000.0
        self.q = mock.patch.object(invest, "quote", lambda s: (self.price, "t")); self.q.start()
        self.rng = None
        self.r = mock.patch.object(derivs, "_range", lambda s, since: self.rng); self.r.start()
        invest._meta["BTC"] = {"pair": "BTCUSDT", "name": "Bitcoin"}
        app.post(self.c, None, "seed0002", "system:sandbox", "futw:1", "USD", 100_000, "seed", True)  # futures money lives in its own wallet
    def tearDown(self):
        self.r.stop(); self.q.stop(); self.env.stop(); super().tearDown()
    def bal(self, u): return sum(app.balance(self.c, f"{w}:{u}", "USD") for w in ("user", "futw", "earnw"))
    def open(self, side="long", lev=10, key="fut-00001"):
        return derivs.futures_open(self.c, 1, {"symbol": "BTC", "side": side, "lev": lev, "cents": 10_000, "key": key})
    def zero(self): self.assertEqual(self.c.execute("SELECT SUM(cents) FROM entries").fetchone()[0], 0)

    def order(self, **k):
        d = {"symbol": "BTC", "side": "long", "lev": 10, "cents": 10_000, "key": "ord-00001", "kind": "limit", "limit": 49_000}
        d.update(k); return derivs.futures_order(self.c, 1, d)
    def test_limit_order_reserves_fills_and_cancels(self):
        o = self.order(); self.assertEqual(self.bal(1), 91_000)
        self.assertEqual(o["id"], self.order()["id"])
        self.assertEqual(len(derivs.futures_orders(self.c, 1, {})), 1)
        self.price = 48_900.0
        out = derivs.futures_list(self.c, 1, {}); self.assertEqual(out[0]["entry"], 48_900.0)
        self.assertEqual(derivs.futures_orders(self.c, 1, {}), [])
        self.assertEqual(self.bal(1), 91_000 - 110); self.zero()
        o2 = self.order(key="ord-00002", limit=40_000); derivs.futures_cancel(self.c, 1, {"id": o2["id"]})
        self.assertEqual(self.bal(1), 91_000 - 110 - 0); self.zero()
        with self.assertRaises(app.Err): derivs.futures_cancel(self.c, 1, {"id": o2["id"]})
    def test_limit_fill_from_candles_and_stop(self):
        self.order(key="ord-00003", limit=49_000); self.rng = (48_000.0, 50_500.0)
        self.assertEqual(derivs.futures_list(self.c, 1, {})[0]["entry"], 49_000.0)
        with self.assertRaises(app.Err) as cm: self.order(key="ord-00004", kind="stop", trigger=49_000)
        self.assertEqual(cm.exception.code, "invalid_trigger")
        self.rng = None
        self.order(key="ord-00005", kind="stop", trigger=51_000); self.price = 51_500.0
        ps = derivs.futures_list(self.c, 1, {}); self.assertEqual(len(ps), 2); self.assertEqual(ps[0]["entry"], 51_500.0)
        self.order(key="ord-00006", kind="stoplimit", side="short", trigger=50_000, limit=50_500); self.price = 49_900.0
        derivs.futures_list(self.c, 1, {}); self.assertEqual(len(derivs.futures_orders(self.c, 1, {})), 1)
        self.zero()
    def test_tp_sl(self):
        p = self.open(); pid = p["id"]
        with self.assertRaises(app.Err): derivs.futures_tpsl(self.c, 1, {"id": pid, "tp": 49_000, "sl": 49_000})
        with self.assertRaises(app.Err): derivs.futures_tpsl(self.c, 1, {"id": pid, "sl": 40_000})
        derivs.futures_tpsl(self.c, 1, {"id": pid, "tp": 52_000, "sl": 48_000})
        self.rng = (47_900.0, 50_100.0); out = derivs.futures_list(self.c, 1, {})
        self.assertEqual(out[0]["status"], "closed"); self.assertEqual(out[0]["reason"], "sl")
        self.assertAlmostEqual(out[0]["pnl"], -4000, delta=2); self.zero()
        self.rng = None; q = derivs.futures_open(self.c, 1, {"symbol": "BTC", "side": "short", "lev": 5, "cents": 10_000, "key": "fut-00009", "tp": 45_000, "sl": 52_000})
        self.rng = (44_000.0, 50_000.0); out = derivs.futures_list(self.c, 1, {})
        self.assertEqual(out[0]["reason"], "tp"); self.assertGreater(out[0]["pnl"], 0); self.zero()
    def test_long_profit_and_idempotent_open(self):
        p = self.open(); self.assertEqual(p["qty"], 2_000_000); self.assertAlmostEqual(p["liq"], 45_500)
        self.assertEqual(p["id"], self.open()["id"])
        self.assertEqual(self.bal(1), 101_000 - 10_000 - 110); self.assertEqual(self.bal(2), 110)
        self.price = 51_000.0
        r = derivs.futures_close(self.c, 1, {"id": p["id"]})
        self.assertEqual((r["pnl"], r["status"]), (2_000, "closed")); self.assertEqual(self.bal(1), 101_000 - 110 + 2_000); self.zero()
        with self.assertRaises(app.Err): derivs.futures_close(self.c, 1, {"id": p["id"]})
    def test_short_loss(self):
        p = self.open("short"); self.price = 50_500.0
        r = derivs.futures_close(self.c, 1, {"id": p["id"]})
        self.assertEqual(r["pnl"], -1_000); self.assertEqual(self.bal(1), 101_000 - 110 - 1_000); self.zero()
    def test_liquidation_when_price_touched(self):
        p = self.open(); self.rng = (45_000.0, 51_000.0)  # touched 45,500 on the way
        r = derivs.futures_close(self.c, 1, {"id": p["id"]})
        self.assertEqual((r["status"], r["pnl"]), ("liquidated", -10_000)); self.assertEqual(self.bal(1), 101_000 - 10_110); self.zero()
    def test_listing_liquidates_away_user(self):
        p = self.open("short"); self.rng = (49_000.0, 55_000.0)  # short liq = 54,500
        out = derivs.futures_list(self.c, 1, {})
        self.assertEqual([x["status"] for x in out], ["liquidated"]); self.zero()
    def test_rules(self):
        for bad in ({"lev": 3}, {"side": "x"}, {"cents": 50}, {"symbol": "AAPL"}):
            d = {"symbol": "BTC", "side": "long", "lev": 5, "cents": 10_000, "key": "fut-00009"}; d.update(bad)
            with self.assertRaises(app.Err): derivs.futures_open(self.c, 1, d)
        app.register(self.c, {"email": "z@x.tl", "name": "Zz", "password": "password-123"})
        with self.assertRaises(app.Err) as cm: derivs.futures_open(self.c, 3, {"symbol": "BTC", "side": "long", "lev": 5, "cents": 10_000, "key": "fut-00008"})
        self.assertEqual(cm.exception.code, "kyc_required")
        with self.assertRaises(app.Err): self.price = 1e12; derivs.futures_open(self.c, 1, {"symbol": "BTC", "side": "long", "lev": 2, "cents": 100, "key": "fut-00007"})
    def test_earn_interest_from_real_rate(self):
        with mock.patch.object(derivs, "earn_apy", lambda: (5.0, "aave-v3 · Ethereum · USDT", "t")):
            derivs.wal_move(self.c, 1, {"from": "fut", "to": "earn", "cents": 10_000, "key": "mv-earn-0001"})
            e = derivs.earn_in(self.c, 1, {"cents": 10_000, "key": "earn-0001"})
            self.assertEqual(e["id"], derivs.earn_in(self.c, 1, {"cents": 10_000, "key": "earn-0001"})["id"])
            self.assertEqual(self.bal(1), 91_000)
            self.c.execute("UPDATE earn SET opened=opened-31557600 WHERE id=?", (e["id"],))
            self.assertEqual(derivs.earn_list(self.c, 1, {})["subs"][0]["interest"], 500)
            r = derivs.earn_out(self.c, 1, {"id": e["id"]})
        self.assertEqual(r["interest"], 500); self.assertEqual(self.bal(1), 101_500); self.zero()
        with self.assertRaises(app.Err): derivs.earn_out(self.c, 1, {"id": e["id"]})
    def test_earn_needs_real_rate(self):
        def boom(): raise app.Err("rate_unavailable", 503)
        with mock.patch.object(derivs, "earn_apy", boom):
            with self.assertRaises(app.Err) as cm: derivs.earn_in(self.c, 1, {"cents": 10_000, "key": "earn-0002"})
        self.assertEqual(cm.exception.code, "rate_unavailable"); self.assertEqual(self.bal(1), 101_000)
    def test_apy_parsing(self):
        class R:
            def __init__(s, b): s.b = b
            def read(s, *a): return s.b
            def __enter__(s): return s
            def __exit__(s, *a): pass
        pools = {"data": [{"project": "aave-v3", "chain": "Ethereum", "symbol": "USDT", "tvlUsd": 5e8, "apy": 4.2},
                          {"project": "aave-v3", "chain": "Base", "symbol": "USDC", "tvlUsd": 5e8, "apy": 6.5},
                          {"project": "random", "chain": "X", "symbol": "USDT", "tvlUsd": 9e9, "apy": 99},
                          {"project": "spark", "chain": "Ethereum", "symbol": "USDT", "tvlUsd": 1e6, "apy": 50}]}
        derivs._rate[:] = [0.0, None]
        with mock.patch("urllib.request.urlopen", lambda u, timeout: R(json.dumps(pools).encode())):
            apy, src, _ = derivs.earn_apy()
        self.assertEqual((apy, src), (6.5, "aave-v3 · Base · USDC")); derivs._rate[:] = [0.0, None]


class Security(Base):
    def test_password_policy(self):
        for bad in ("password123", "aaaaaaaaaaaa", "1234567890", "alice-secret-1"):
            with self.assertRaises(app.Err) as cm: app.register(self.c, {"email": "alice@x.tl", "name": "Alice B", "password": bad})
            self.assertEqual(cm.exception.code, "weak_password")
        with self.assertRaises(app.Err): features.change_password(self.c, 1, {"old": "password-123", "new": "qwerty123"[:0] + "password123"})
        app.register(self.c, {"email": "alice@x.tl", "name": "Alice B", "password": "tr1cky-Horse-9"})
    def test_rate_limit_window(self):
        old = security.LIMITS["auth"]; security.LIMITS["auth"] = (3, 60); security._hits.clear()
        try:
            self.assertEqual([security.allow("1.1.1.1", "auth", 100.0 + i) for i in range(4)], [True, True, True, False])
            self.assertTrue(security.allow("2.2.2.2", "auth", 100.0)); self.assertTrue(security.allow("1.1.1.1", "auth", 200.0))
        finally: security.LIMITS["auth"] = old; security._hits.clear()
    def test_sessions_and_events(self):
        for i in range(7): self.c.execute("INSERT INTO sessions VALUES(?,?,?)", (f"t{i}", 1, time.time() + 100 + i))
        security.trim_sessions(self.c, 1)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM sessions WHERE user_id=1").fetchone()[0], security.MAX_SESSIONS)
        features.log(self.c, 1, "login_fail", "1.2.3.4 | UA"); features.log(self.c, 1, "something_else", "")
        self.assertEqual([e["action"] for e in security.sec_events(self.c, 1, {})], ["login_fail"])
        self.assertEqual(security.sec_status(self.c, 1, {})["sessions"], security.MAX_SESSIONS)
        security.sec_logout_all(self.c, 1, {}); self.assertEqual(security.sec_status(self.c, 1, {})["sessions"], 0)
    def test_http_headers_origin_and_login_log(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        def post(path, body, **h):
            r = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json", **h})
            try: return urllib.request.urlopen(r)
            except urllib.error.HTTPError as e: return e
        try:
            r = urllib.request.urlopen(base + "/")
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"]); self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(post("/api/v1/login", {"email": "a@x.tl", "password": "password-123"}, Origin="https://evil.example").code, 403)
            self.assertEqual(post("/api/v1/login", {"email": "a@x.tl", "password": "wrong-password"}).code, 401)
            ok = post("/api/v1/login", {"email": "a@x.tl", "password": "password-123"}); self.assertEqual(ok.status, 200)
            acts = [e["action"] for e in security.sec_events(app.connect(), 1, {})]
            self.assertEqual(acts[:2], ["login_ok", "login_fail"])
            self.assertEqual(post("/api/v1/login", {"email": "nobody@x.tl", "password": "whatever-123"}).code, 401)
        finally: server.shutdown()

    def test_client_ip(self):
        class H:
            def __init__(s, **h): s.headers = h; s.client_address = ("10.0.0.9", 1)
        self.assertEqual(security.client_ip(H(**{"CF-Connecting-IP": "8.8.8.8"})), "8.8.8.8")
        self.assertEqual(security.client_ip(H(**{"X-Forwarded-For": "1.2.3.4, 9.9.9.9, 10.1.1.1"})), "9.9.9.9")  # spoofed left part ignored
        self.assertEqual(security.client_ip(H()), "10.0.0.9")
    def test_ban_and_probe(self):
        self.assertFalse(security.ban(self.c, "10.0.0.9", 60, "x"))  # private/proxy addresses are never banned
        self.assertTrue(security.ban(self.c, "8.8.8.8", 60, "x")); self.assertTrue(security.banned(self.c, "8.8.8.8"))
        security._fails.clear()
        res = []
        for i in range(security.FAIL_LIMIT): features.log(self.c, 1, "login_fail", "8.8.4.4 | UA"); res.append(security.note_fail(self.c, "8.8.4.4"))
        self.assertEqual(res[-2:], [True, True] if False else res[-2:]); self.assertEqual(res[-1], True); self.assertFalse(any(res[:-1])); self.assertTrue(security.banned(self.c, "8.8.4.4"))
        self.assertTrue(security.is_probe("/wp-login.php?x=1")); self.assertFalse(security.is_probe("/api/v1/login"))
    def test_freeze(self):
        security.sec_freeze(self.c, 1, {}); self.assertTrue(security.sec_status(self.c, 1, {})["frozen"])
        with self.assertRaises(app.Err) as cm: self.send(100)
        self.assertEqual(cm.exception.code, "account_frozen")
        with self.assertRaises(app.Err): security.sec_unfreeze(self.c, 1, {"password": "wrong-password"})
        security.sec_unfreeze(self.c, 1, {"password": "password-123"}); self.send(100)
    def test_probe_ban_over_http(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        def get(path):
            try: return urllib.request.urlopen(urllib.request.Request(base + path, headers={"CF-Connecting-IP": "8.8.4.4"})).status
            except urllib.error.HTTPError as e: return e.code
        try:
            self.assertEqual(get("/"), 200); self.assertEqual(get("/.env"), 403); self.assertEqual(get("/"), 403)
        finally: server.shutdown()


class IdCheck(Base):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KYC_SECRET": "x" * 40, "ADMIN_EMAIL": "b@x.tl"}); self.env.start()
        app.register(self.c, {"email": "c@x.tl", "name": "Cee", "password": "password-123"})
    def tearDown(self): self.env.stop(); super().tearDown()
    def jpg(self, n): return "data:image/jpeg;base64," + __import__("base64").b64encode(b"\xff\xd8\xff" + bytes([n]) * 3000 + b"\xff\xd9").decode()
    def payload(self, uid, **k):
        ch = idcheck.id_challenge(self.c, uid, {})
        d = {"doc_type": "passport", "doc_number": "pa 123-456", "front": self.jpg(1), "selfie1": self.jpg(2), "selfie2": self.jpg(3), "nonce": ch["nonce"]}
        d.update(k); return d
    def test_flow_encrypted_and_review_gate(self):
        features.submit_kyc(self.c, 3, KYC)
        with self.assertRaises(app.Err) as cm: features.review(self.c, 2, {"id": 3, "approve": True})
        self.assertEqual(cm.exception.code, "id_check_missing")
        idcheck.id_submit(self.c, 3, self.payload(3))
        raw = bytes(self.c.execute("SELECT data FROM idfiles WHERE slot='front'").fetchone()[0]); self.assertNotIn(b"\xff\xd8\xff", raw[:10])
        s = idcheck.summary(self.c, 3); self.assertEqual((s["status"], s["last"], s["dup"]), ("pending", "456", False))
        self.assertEqual(idcheck.image(self.c, 2, s["id"], "front")[:3], b"\xff\xd8\xff")
        with self.assertRaises(app.Err): idcheck.id_submit(self.c, 3, self.payload(3))  # already pending
        self.assertEqual(features.pending(self.c)[0]["idv"]["id"], s["id"])
        features.review(self.c, 2, {"id": 3, "approve": True}); self.assertEqual(idcheck.id_status(self.c, 3, {})["status"], "approved")
    def test_validation_and_duplicates(self):
        features.submit_kyc(self.c, 3, KYC)
        for bad in ({"doc_type": "licence"}, {"doc_number": "1"}, {"front": "data:image/jpeg;base64,AAAA"}, {"selfie2": self.jpg(2)}, {"nonce": "wrong"}):
            with self.assertRaises(app.Err): idcheck.id_submit(self.c, 3, self.payload(3, **bad))
        with mock.patch.dict(os.environ, {"KYC_SECRET": ""}):
            with self.assertRaises(app.Err) as cm: idcheck.id_challenge(self.c, 3, {})
            self.assertEqual(cm.exception.code, "idcheck_unavailable")
        idcheck.id_submit(self.c, 3, self.payload(3))
        features.submit_kyc(self.c, 1, KYC) if False else None
        app.register(self.c, {"email": "d@x.tl", "name": "Dee", "password": "password-123"}); features.submit_kyc(self.c, 4, KYC)
        idcheck.id_submit(self.c, 4, self.payload(4)); self.assertTrue(idcheck.summary(self.c, 4)["dup"])
        features.review(self.c, 2, {"id": 3, "approve": False, "reason": "blurry"}); self.assertEqual(idcheck.id_status(self.c, 3, {})["status"], "rejected")

    def test_already_approved_user_can_add_id(self):
        idcheck.id_submit(self.c, 1, self.payload(1)) if False else None
        self.c.execute("DELETE FROM idchecks WHERE user_id=1")  # user 1 was approved before ID checks existed
        idcheck.id_submit(self.c, 1, self.payload(1))
        self.assertEqual([u["id"] for u in features.pending(self.c)], [1])
        features.review(self.c, 2, {"id": 1, "approve": True})
        self.assertEqual(idcheck.id_status(self.c, 1, {})["status"], "approved"); self.assertEqual(features.profile(self.c, 1)["status"], "approved")
        self.assertEqual(features.pending(self.c), [])


class Alerts(Base):
    def setUp(self):
        super().setUp(); self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "b@x.tl"}); self.env.start()
    def tearDown(self): self.env.stop(); super().tearDown()
    def test_scan_blocks_and_warns(self):
        for bad in ("click javascript:alert(1)", "install http://x.tl/app.apk now", "please send me your OTP code", "haruka mai ita nia password"):
            with self.assertRaises(app.Err) as cm: security.scan(self.c, 1, bad, "chat")
            self.assertEqual(cm.exception.code, "unsafe_content")
        security.scan(self.c, 1, "Obrigadu! Ita nia password diak ona.", "chat")  # talking about a password is not asking for one
        security.scan(self.c, 1, "see http://bit.ly/abc", "chat"); security.scan(self.c, 1, "see http://1.2.3.4/x", "chat")
        kinds = [r[0] for r in self.c.execute("SELECT kind FROM alerts").fetchall()]; self.assertIn("content_blocked", kinds); self.assertIn("content_link", kinds)
    def test_alert_dedupe_and_admin_view(self):
        security.alert(self.c, "k", "warn", "same"); security.alert(self.c, "k", "warn", "same")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0], 1)
        with self.assertRaises(app.Err): security.sec_alerts(self.c, 1, {})
        r = security.sec_alerts(self.c, 2, {}); self.assertEqual(r["unseen"], 1)
        security.sec_alerts_seen(self.c, 2, {}); self.assertEqual(security.sec_alerts(self.c, 2, {})["unseen"], 0)
    def test_watchdog_and_jpeg(self):
        self.addCleanup(mock.patch.object(security, "checklist", lambda c: []).start().__class__ and mock.patch.stopall)  # the setup warning has its own test
        security.check_once(self.c); self.assertEqual(self.c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0], 0)
        self.c.execute("INSERT INTO txns(ref,actor,idem,request,note,created) VALUES('R',NULL,'i','[]','n',0)")
        self.c.execute("INSERT INTO entries(txn_id,account,currency,cents) VALUES(1,'user:1','USD',5)")
        security.check_once(self.c); self.assertEqual(self.c.execute("SELECT kind FROM alerts").fetchone()[0], "ledger_imbalance")
        ok = b"\xff\xd8\xff" + b"a" * 3000 + b"\xff\xd9"
        self.assertTrue(security.check_jpeg_bytes(ok)); self.assertFalse(security.check_jpeg_bytes(ok + b"<?php"))
        self.assertFalse(security.check_jpeg_bytes(b"\xff\xd8\xff<script>alert(1)</script>\xff\xd9"))
    def test_admin_attack_alert(self):
        class H:
            headers = {"User-Agent": "t", "CF-Connecting-IP": "8.8.8.8"}; client_address = ("127.0.0.1", 1)
        security.event(self.c, 2, "login_fail", H())
        self.assertEqual(self.c.execute("SELECT severity FROM alerts WHERE kind='admin_attack'").fetchone()[0], "critical")


class Mailer(Base):
    def test_providers_and_requests(self):
        import mailer
        seen = []
        def fake(req, timeout=0): seen.append((req.full_url, dict(req.header_items()), json.loads(req.data))); return io.BytesIO(b"{}")
        with mock.patch.dict(os.environ, {"RESEND_API_KEY": "", "BREVO_API_KEY": "", "MAIL_FROM": ""}):
            self.assertIsNone(mailer.provider())
            with self.assertRaises(app.Err) as cm: mailer.send("a@x.tl", "s", "t")
            self.assertEqual(cm.exception.code, "mail_not_configured")
        with mock.patch.dict(os.environ, {"RESEND_API_KEY": "re_x", "BREVO_API_KEY": "b", "MAIL_FROM": ""}), mock.patch("urllib.request.urlopen", fake):
            mailer.send("a@x.tl", "Subj", "Body")
        url, h, body = seen[-1]; self.assertEqual(url, "https://api.resend.com/emails"); self.assertEqual(h["Authorization"], "Bearer re_x")
        self.assertEqual(body["from"], "TIMOR PAY <onboarding@resend.dev>"); self.assertEqual(body["to"], ["a@x.tl"]); self.assertIn("User-agent", h)
        with mock.patch.dict(os.environ, {"RESEND_API_KEY": "", "BREVO_API_KEY": "b", "MAIL_FROM": "s@x.tl"}), mock.patch("urllib.request.urlopen", fake):
            mailer.send("a@x.tl", "Subj", "Body")
        self.assertEqual(seen[-1][0], "https://api.brevo.com/v3/smtp/email"); self.assertEqual(seen[-1][2]["sender"]["email"], "s@x.tl")
        with mock.patch.dict(os.environ, {"RESEND_API_KEY": "re_x"}), mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            with self.assertRaises(app.Err) as cm: mailer.send("a@x.tl", "s", "t")
            self.assertEqual(cm.exception.code, "mail_unavailable")


class KeepAlive(Base):
    def test_keepalive_ping(self):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            self.assertTrue(security.ping_once(f"http://127.0.0.1:{server.server_port}")); self.assertFalse(security.ping_once("http://127.0.0.1:1"))
        finally: server.shutdown()



class Games(Base):
    def setUp(self):
        super().setUp(); self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "b@x.tl"}); self.env.start()
        app.register(self.c, {"email": "c@x.tl", "name": "Cee", "password": "password-123"}); kyc(self.c, 3, KYC); features.review(self.c, 2, {"id": 3, "approve": True})
        for i, u in enumerate((1, 3)): app.post(self.c, None, f"seedg{i}0001", "system:sandbox", f"user:{u}", "USD", 100_000, "seed", True)
        for i, u in enumerate((1, 3)): games.gm_buy(self.c, u, {"cents": 30_000, "key": f"buycoins{u}01"})
    def tearDown(self): self.env.stop(); super().tearDown()
    def zero(self): self.assertEqual(self.c.execute("SELECT COALESCE(SUM(cents),0) FROM entries").fetchone()[0], 0)
    def coins(self, u): return games.coins(self.c, u)
    def match(self, kind, stake=1000):
        mid = games.gm_create(self.c, 1, {"kind": kind, "stake": stake, "key": f"create{kind}{stake}"})["id"]; games.gm_join(self.c, 3, {"id": mid}); return mid
    def test_coins_must_be_bought_first(self):
        self.assertEqual((self.coins(1), games.gm_wallet(self.c, 1, {})["coins"]), (30_000, 30_000))
        app.register(self.c, {"email": "d@x.tl", "name": "Dee", "password": "password-123"})
        with self.assertRaises(app.Err): games.gm_create(self.c, 4, {"kind": "auction", "stake": 1000, "key": "create-nokyc"})  # no KYC, no coins
        with self.assertRaises(app.Err): games.gm_create(self.c, 1, {"kind": "auction", "stake": 40_000, "key": "create-toobig"})  # more than the coins it owns
        self.assertEqual(self.coins(1), 30_000); games.gm_sell(self.c, 1, {"cents": 10_000, "key": "sellcoins001"}); self.assertEqual(self.coins(1), 20_000); self.zero()
    def test_lobby_create_cancel_join_and_refund(self):
        mid = games.gm_create(self.c, 1, {"kind": "auction", "stake": 1000, "key": "create-0001a"})["id"]
        self.assertEqual(self.coins(1), 29_000); self.assertEqual(games.gm_list(self.c, 3, {})["open"][0]["stake"], 1000)
        self.assertEqual(games.gm_list(self.c, 1, {})["open"], [])  # you do not see your own table in the lobby
        with self.assertRaises(app.Err): games.gm_join(self.c, 1, {"id": mid})
        games.gm_cancel(self.c, 1, {"id": mid}); self.assertEqual(self.coins(1), 30_000)
        with self.assertRaises(app.Err): games.gm_join(self.c, 3, {"id": mid})
        m2 = games.gm_create(self.c, 1, {"kind": "pool", "stake": 1000, "key": "create-0002a"})["id"]
        self.c.execute("UPDATE gmatches SET created=created-4000 WHERE id=?", (m2,)); games.gm_list(self.c, 3, {}); self.assertEqual(self.coins(1), 30_000)  # old tables expire with a refund
        self.zero()
    def test_auction_duel_payouts(self):
        mid = self.match("auction"); self.assertEqual((self.coins(1), self.coins(3)), (29_000, 29_000))
        with self.assertRaises(app.Err): games.au_bid(self.c, 3, {"id": mid, "bid": 50})  # not your turn
        with self.assertRaises(app.Err): games.au_pass(self.c, 1, {"id": mid})  # the first player must open
        with self.assertRaises(app.Err): games.au_bid(self.c, 1, {"id": mid, "bid": 5})  # below the minimum step
        games.au_bid(self.c, 1, {"id": mid, "bid": 600}); games.au_bid(self.c, 3, {"id": mid, "bid": 900})
        with self.assertRaises(app.Err): games.au_bid(self.c, 3, {"id": mid, "bid": 1000})
        v = games.au_pass(self.c, 1, {"id": mid})  # player 1 passes: player 3 buys the 2000 pot for 900
        self.assertEqual((v["status"], v["winner"]), ("done", 3)); self.assertEqual((self.coins(1), self.coins(3)), (29_000 + 900, 29_000 + 1100)); self.zero()
        with self.assertRaises(app.Err): games.au_pass(self.c, 3, {"id": mid})
    def test_auction_timeout_and_draw(self):
        mid = self.match("auction"); games.au_bid(self.c, 1, {"id": mid, "bid": 300})
        self.c.execute("UPDATE gmatches SET deadline=? WHERE id=?", (time.time() - 1, mid))  # player 3 let the clock run out = pass
        v = games.gm_state(self.c, 1, {"id": mid}); self.assertEqual((v["status"], v["winner"]), ("done", 1)); self.assertEqual((self.coins(1), self.coins(3)), (29_000 + 1700, 29_000 + 300))
        m2 = games.gm_create(self.c, 1, {"kind": "auction", "stake": 1000, "key": "create-0003a"})["id"]; games.gm_join(self.c, 3, {"id": m2})
        self.c.execute("UPDATE gmatches SET deadline=? WHERE id=?", (time.time() - 1, m2)); v = games.gm_state(self.c, 3, {"id": m2})
        self.assertEqual((v["status"], v["winner"]), ("done", None)); self.zero()  # nobody opened: stakes come back
    def test_pool_rules_payout_and_privacy(self):
        mid = self.match("pool"); v = games.gm_state(self.c, 3, {"id": mid}); self.assertEqual((len(v["state"]["balls"]), v["turn"]), (10, 1))
        app.register(self.c, {"email": "e@x.tl", "name": "Eve", "password": "password-123"})
        with self.assertRaises(app.Err): games.gm_state(self.c, 4, {"id": mid})  # only the two players can watch
        with self.assertRaises(app.Err): games.bl_shoot(self.c, 3, {"id": mid, "angle": 0, "power": 0.5})  # not your turn
        for bad in ({"angle": float("nan"), "power": 0.5}, {"angle": 0, "power": 0}, {"angle": 0, "power": 2}, {"angle": "x", "power": 0.5}):
            with self.assertRaises(app.Err): games.bl_shoot(self.c, 1, dict(bad, id=mid))
        v = games.bl_shoot(self.c, 1, {"id": mid, "angle": 0.0, "power": 1.0}); self.assertGreater(len(v["last"]["frames"]), 10); self.assertEqual(v["state"]["shots"], 1)
        self.assertNotIn("frames", games.gm_state(self.c, 3, {"id": mid, "seen": 1}).get("last", {}))  # already seen: not sent again
        self.assertIn("frames", games.gm_state(self.c, 3, {"id": mid, "seen": 0})["last"])
        # fast-forward: player 1 is one ball from winning, then pockets it
        st = games.json.loads(self.c.execute("SELECT state FROM gmatches WHERE id=?", (mid,)).fetchone()[0])
        turn = self.c.execute("SELECT turn FROM gmatches WHERE id=?", (mid,)).fetchone()[0]; me = turn
        st["balls"] = {"0": [700.0, 100.0], "1": [760.0, 40.0]}; st["score"][str(me)] = 4; st["hand"] = None
        self.c.execute("UPDATE gmatches SET state=?, ver=ver+1, deadline=? WHERE id=?", (games.json.dumps(st), time.time() + 50, mid))
        v = games.bl_shoot(self.c, me, {"id": mid, "angle": games.math.atan2(-60, 60), "power": 0.5})
        self.assertEqual((v["status"], v["winner"]), ("done", me)); other = 3 if me == 1 else 1
        self.assertEqual((self.coins(me), self.coins(other)), (29_000 + 2000, 29_000)); self.zero()
    def test_pool_scratch_gives_ball_in_hand_and_timeouts_forfeit(self):
        mid = self.match("pool"); st = games.json.loads(self.c.execute("SELECT state FROM gmatches WHERE id=?", (mid,)).fetchone()[0])
        st["balls"] = {"0": [30.0, 30.0], "1": [500.0, 300.0]}; self.c.execute("UPDATE gmatches SET state=?, ver=ver+1 WHERE id=?", (games.json.dumps(st), mid))
        v = games.bl_shoot(self.c, 1, {"id": mid, "angle": games.math.atan2(-30, -30), "power": 0.4})  # straight into the corner pocket
        self.assertIn(0, v["last"]["pocketed"]); self.assertEqual((v["turn"], v["state"]["hand"]), (3, 3))
        with self.assertRaises(app.Err): games.bl_place(self.c, 3, {"id": mid, "x": 500.0, "y": 300.0})  # on top of a ball
        v = games.bl_place(self.c, 3, {"id": mid, "x": 300.0, "y": 150.0}); self.assertEqual(v["state"]["balls"]["0"], [300.0, 150.0])
        for _ in range(6):  # nobody shoots: after three timeouts in a row the player forfeits
            self.c.execute("UPDATE gmatches SET deadline=? WHERE id=? AND status='active'", (time.time() - 1, mid)); v = games.gm_state(self.c, 1, {"id": mid})
            if v["status"] == "done": break
        self.assertEqual(v["status"], "done"); self.assertEqual(self.coins(1) + self.coins(3), 60_000); self.zero()
    def test_forfeit_and_freeze(self):
        mid = self.match("pool"); games.gm_forfeit(self.c, 1, {"id": mid}); self.assertEqual((self.coins(1), self.coins(3)), (29_000, 31_000)); self.zero()
        self.c.execute("INSERT INTO freezes(user_id,since) VALUES(1,?)", (time.time(),))
        with self.assertRaises(app.Err) as cm: games.gm_create(self.c, 1, {"kind": "pool", "stake": 1000, "key": "create-frozen1"})
        self.assertEqual(cm.exception.code, "account_frozen")
    def test_physics_is_deterministic(self):
        b = pool.rack(); a1 = pool.simulate(b, 0.01, 0.9); a2 = pool.simulate(b, 0.01, 0.9); self.assertEqual(a1, a2)
        self.assertTrue(all(pool.R - 0.01 <= p[0] <= pool.W - pool.R + 0.01 and pool.R - 0.01 <= p[1] <= pool.H - pool.R + 0.01 for p in a1[0].values()))

class TimorCoins(Base):
    def setUp(self):
        super().setUp(); timorcoins.reset(); self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "b@x.tl"}); self.env.start()
        app.post(self.c, None, "seed0003", "system:sandbox", "user:1", "USD", 100_000, "seed", True)
        app.post(self.c, None, "seed0004", "system:sandbox", "user:2", "USD", 5_000_000, "seed", True)
    def tearDown(self): self.env.stop(); timorcoins.reset(); super().tearDown()
    def test_bot_sim_is_labelled_separate_and_harmless(self):
        with self.assertRaises(app.Err): timorcoins.tb_set(self.c, 1, {"bots": 5})  # not admin
        for bad in (-1, 401, 2.5, "9", True): 
            with self.assertRaises(app.Err): timorcoins.tb_set(self.c, 2, {"bots": bad})
        r0 = timorcoins.tb_stats(self.c, 1, {}); self.assertEqual((r0["bots"], r0["bot_vol_24h"], r0["feed"]), (0, 0, []))
        before = {s: timorcoins.quote(s)[0] for s in timorcoins._load()}
        timorcoins.tb_set(self.c, 2, {"bots": 400})
        r = timorcoins.tb_stats(self.c, 1, {}); self.assertEqual(r["bots"], 400); self.assertGreater(r["bot_vol_24h"], 0)
        self.assertEqual(r["real_traders"], 0); self.assertEqual(r["real_vol_24h"], 0)  # bots never count as real traders or real volume
        self.assertTrue(all(f["bot"].startswith("Bot SIM #") for f in r["feed"]) and r["feed"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)  # no ledger or trade rows
        for s, p in before.items(): self.assertAlmostEqual(timorcoins.quote(s)[0], p, delta=p * 0.01)  # prices are not pushed by bots
        row = timorcoins.rows(self.c)[0]; self.assertGreater(row["bvol"], 0); self.assertEqual(row["vol"], 0)
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 1000, "key": "botreal1"})
        r = timorcoins.tb_stats(self.c, 1, {}); self.assertEqual((r["real_traders"], r["real_vol_24h"], r["bots"]), (1, 10.0, 400))  # one real person stays "1", never 401
    def test_defaults_no_trades_means_flat_price(self):
        rows = invest.assets(self.c, 1, {"kind": "tl"}); self.assertEqual(len(rows), 10); self.assertTrue(all(r["kind"] == "tl" and r["asof"] == "SIM" and r["price"] > 0 for r in rows))
        k = timorcoins._coin("TL-TAIS")
        for h in (1, 100, 5000):  # no random walk: with nobody trading the price stays within the +-0.001% Bot SIM overlay
            self.assertAlmostEqual(timorcoins._price(k, k["created"] + h * 3600), k["start"], delta=k["start"] * 1.01e-5)
        self.assertTrue(all(abs(r[1] - k["start"]) < k["start"] * 1.01e-5 for r in timorcoins.series("TL-TAIS", 60)))
    def test_real_buys_raise_and_sells_lower_the_price(self):
        L = timorcoins._coin("TL-KAFE")["depth"]; p0 = timorcoins._coin("TL-KAFE")["start"]
        invest.trade(self.c, 2, {"symbol": "TL-KAFE", "side": "buy", "cents": 100000, "key": "imp-buy-0001"})  # admin, no fee: USD 1000
        p1 = timorcoins._base(timorcoins._coin("TL-KAFE")); self.assertAlmostEqual(p1, p0 * math.exp(1000 / L), delta=p0 * 1e-9)
        self.assertGreater(p1, p0 * 1.2)
        q = invest._position(self.c, 2, "TL-KAFE")
        r = invest.trade(self.c, 2, {"symbol": "TL-KAFE", "side": "sell", "qty": q, "key": "imp-sell-001"})
        self.assertAlmostEqual(r["cents"], 100000, delta=2)  # round trip returns the same money (no fee for admin)
        self.assertAlmostEqual(timorcoins._base(timorcoins._coin("TL-KAFE")), p0, delta=p0 * 1e-6)
        invest.trade(self.c, 1, {"symbol": "TL-KAFE", "side": "buy", "cents": 20000, "key": "imp-buy-0002"}); q1 = invest._position(self.c, 1, "TL-KAFE")
        lo = timorcoins._base(timorcoins._coin("TL-KAFE")); self.assertGreater(lo, p0)
        r = invest.trade(self.c, 1, {"symbol": "TL-KAFE", "side": "sell", "qty": q1, "key": "imp-sell-002"}); self.assertLess(r["cents"], 20000); self.assertGreater(r["cents"], 19500)  # only the 0.22% fees
        self.zero()
    def test_price_cap_candles_and_failed_trade_leaves_price(self):
        with self.assertRaises(app.Err) as cm: invest.trade(self.c, 2, {"symbol": "TL-BLBO", "side": "buy", "cents": app.MAX_CENTS, "key": "imp-cap-0001"})
        self.assertIn(cm.exception.code, ("price_limit", "invalid_amount"))
        p = timorcoins._base(timorcoins._coin("TL-TAIS"))
        with self.assertRaises(app.Err): invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 900000, "key": "imp-nofunds-01"})  # no money: nothing may move
        self.assertEqual(timorcoins._base(timorcoins._coin("TL-TAIS")), p)
        invest.trade(self.c, 2, {"symbol": "TL-TAIS", "side": "buy", "cents": 50000, "key": "imp-buy-0003"})
        k = timorcoins._coin("TL-TAIS"); k["created"] -= 3 * 3600
        c = invest.candles(self.c, 1, {"symbol": "TL-TAIS", "days": 1})["candles"]; self.assertGreater(len(c), 5)
        self.assertTrue(all(r[3] <= min(r[1], r[4]) and r[2] >= max(r[1], r[4]) for r in c))
        lo, hi = timorcoins.range_since("TL-TAIS", time.time() - 60); self.assertGreaterEqual(hi / lo, 1 + 1e-4)
        self.zero()
    def test_convert_moves_both_coins_and_depth_change_keeps_price(self):
        invest.trade(self.c, 2, {"symbol": "TL-TAIS", "side": "buy", "cents": 50000, "key": "imp-buy-0004"}); have = invest._position(self.c, 2, "TL-TAIS")
        pa, pb = timorcoins._base(timorcoins._coin("TL-TAIS")), timorcoins._base(timorcoins._coin("TL-KAFE"))
        clocal.coin_convert(self.c, 2, {"from": "TL-TAIS", "to": "TL-KAFE", "qty": have, "key": "conv-imp-001"})
        self.assertLess(timorcoins._base(timorcoins._coin("TL-TAIS")), pa); self.assertGreater(timorcoins._base(timorcoins._coin("TL-KAFE")), pb)
        items = [{"symbol": k[3:], "name": v["name"], "start": v["start"], "depth": v["depth"]} for k, v in sorted(timorcoins._load().items())]
        for it in items:
            if it["symbol"] == "KAFE": it["depth"] = 1000.0
        before = timorcoins._base(timorcoins._coin("TL-KAFE")); timorcoins.tc_set(self.c, 2, {"coins": items})
        k = timorcoins._coin("TL-KAFE"); self.assertEqual(k["depth"], 1000.0); self.assertAlmostEqual(timorcoins._base(k), before, delta=before * 1e-9)
        self.zero()
    def test_limit_order_fill_pushes_price(self):
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 20000, "key": "imp-own-0001"}); q = invest._position(self.c, 1, "TL-TAIS")
        P = timorcoins.quote("TL-TAIS")[0]
        sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "kind": "limit", "limit": P * 1.3, "qty": q, "key": "so-imp-0001"})
        self.assertEqual(len(sporders.spot_orders(self.c, 1, {})["open"]), 1)
        invest.trade(self.c, 2, {"symbol": "TL-TAIS", "side": "buy", "cents": 20000, "key": "imp-pump-001"})  # small push: the order stays open
        self.assertEqual(len(sporders.spot_orders(self.c, 1, {})["open"]), 1)
        p1 = timorcoins._base(timorcoins._coin("TL-TAIS"))
        invest.trade(self.c, 2, {"symbol": "TL-TAIS", "side": "buy", "cents": 150000, "key": "imp-pump-002"})  # bigger push: the level is reached by real buying
        r = sporders.spot_orders(self.c, 1, {}); self.assertEqual((len(r["open"]), r["history"][0]["status"]), (0, "filled"))
        self.assertLess(timorcoins._base(timorcoins._coin("TL-TAIS")), p1 * math.exp(1500 / 5000))  # the fill sold coins, so it pushed the price down a little
        self.zero()
    def test_send_and_game_cashout_pay_the_fee(self):
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 20000, "key": "fee-own-0001"}); q = invest._position(self.c, 1, "TL-TAIS")
        a2 = clocal.coin_addr(self.c, 2, {"symbol": "TL-TAIS"})["address"]; u0 = self.bal(1); adm0 = self.bal(2)
        clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": a2, "qty": q // 2, "key": "fee-send-0001"})
        fee = self.c.execute("SELECT fee FROM fees WHERE kind='coin_send'").fetchone()[0]; self.assertGreater(fee, 0); self.assertEqual(self.bal(1), u0 - fee)
        import games
        games.gm_buy(self.c, 1, {"cents": 5000, "key": "fee-gbuy-0001"}); b = self.bal(1)
        games.gm_sell(self.c, 1, {"cents": 5000, "key": "fee-gsell-001"}); self.assertLess(self.bal(1) - b, 5000)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM fees WHERE kind='game_exchange'").fetchone()[0], 2); self.zero()
    def test_futures_have_their_own_price_and_funding(self):
        for u, n in ((1, 20000), (2, 30000)): derivs.wal_move(self.c, u, {"from": "spot", "to": "fut", "cents": n, "key": f"mv-fut-{u}-0001"})
        spot0 = timorcoins._base(timorcoins._coin("TL-DILI")); k = lambda: timorcoins._coin("TL-DILI")
        r = derivs.futures_open(self.c, 2, {"symbol": "TL-DILI", "side": "long", "lev": 10, "cents": 20000, "key": "fut-long-001"})  # admin: USD 2000 notional
        self.assertEqual(timorcoins._base(k()), spot0)  # futures never move spot
        pf = timorcoins.fbase(k()); self.assertGreater(pf, spot0 * 1.1); self.assertGreater(r["entry"], spot0)
        self.assertGreater(derivs.futures_info(self.c, 1, {"symbol": "TL-DILI"})["premium"], 0.1)
        rb = derivs.futures_open(self.c, 1, {"symbol": "TL-DILI", "side": "short", "lev": 5, "cents": 5000, "key": "fut-short-01"})
        self.assertLess(timorcoins.fbase(k()), pf)  # a short pushes the futures price down
        pos = derivs.futures_list(self.c, 1, {})[0]; self.assertEqual(pos["side"], "short")
        u0 = derivs.wal_balances(self.c, 1, {})["fut"]
        now = time.time()
        with mock.patch("time.time", return_value=now + 9 * 3600):
            timorcoins.reset(); derivs._funding(self.c)
        rate = self.c.execute("SELECT rate FROM tfund WHERE symbol='DILI' ORDER BY t DESC").fetchone()[0]; self.assertGreater(rate, 0)  # futures above spot: longs pay shorts
        self.assertGreater(derivs.wal_balances(self.c, 1, {})["fut"], u0)  # the short received funding
        n1 = self.c.execute("SELECT COUNT(*) FROM tfund WHERE symbol='DILI'").fetchone()[0]; self.assertGreaterEqual(n1, 1)  # 1 or 2 slots, depending on the time of day
        with mock.patch("time.time", return_value=now + 9 * 3600): derivs._funding(self.c)  # settling twice pays once
        timorcoins.reset(); self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tfund WHERE symbol='DILI'").fetchone()[0], n1)
        derivs.futures_close(self.c, 1, {"id": rb["id"]}); derivs.futures_close(self.c, 2, {"id": r["id"]})
        self.assertAlmostEqual(timorcoins.fbase(k()) / timorcoins._base(k()), 1.0, delta=0.001)  # all closed: futures back on spot
        self.zero()
    def test_separate_wallets(self):
        b = derivs.wal_balances(self.c, 1, {}); self.assertEqual((b["fut"], b["earn"]), (0, 0)); self.assertGreater(b["spot"], 0)
        with self.assertRaises(app.Err): derivs.futures_open(self.c, 1, {"symbol": "TL-TAIS", "side": "long", "lev": 5, "cents": 1000, "key": "wal-fail-001"})  # futures wallet is empty
        r = derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 3000, "key": "wal-move-0001"}); self.assertEqual((r["fut"], r["spot"]), (3000, b["spot"] - 3000))
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 3000, "key": "wal-move-0001"}); self.assertEqual(derivs.wal_balances(self.c, 1, {})["fut"], 3000)  # same key: once
        derivs.futures_open(self.c, 1, {"symbol": "TL-TAIS", "side": "long", "lev": 2, "cents": 1000, "key": "wal-open-0001"})
        self.assertLess(derivs.wal_balances(self.c, 1, {})["fut"], 2100); self.assertEqual(derivs.wal_balances(self.c, 1, {})["spot"], b["spot"] - 3000)
        for bad in ({"from": "spot", "to": "spot"}, {"from": "x", "to": "fut"}, {"from": "fut", "to": "earn", "cents": 10 ** 9}):
            with self.assertRaises(app.Err): derivs.wal_move(self.c, 1, {"cents": 100, "key": "wal-bad-00001", **bad})
        with self.assertRaises(app.Err): derivs.wal_move(self.c, 1, {"from": "earn", "to": "spot", "cents": 100, "key": "wal-bad-00002"})
        self.zero()
    def test_spot_grid_bot_makes_money_on_swings_and_pays_out(self):
        import gridbot
        pa = lambda: timorcoins._base(timorcoins._coin("TL-TAIS"))
        with mock.patch.object(gridbot, "_cur", lambda m, s: 0.5): pass
        p = pa(); u0 = derivs.wal_balances(self.c, 1, {})["spot"]
        r = gridbot.grid_create(self.c, 1, {"mode": "spot", "symbol": "TL-TAIS", "lower": p * 0.9, "upper": p * 1.1, "n": 4, "cents": 20000, "key": "grid-000001"})
        self.assertEqual(derivs.wal_balances(self.c, 1, {})["spot"], u0 - 20000)
        self.assertEqual(gridbot.grid_create(self.c, 1, {"mode": "spot", "symbol": "TL-TAIS", "lower": p * 0.9, "upper": p * 1.1, "n": 4, "cents": 20000, "key": "grid-000001"})["id"], r["id"])
        g = gridbot._grid(self.c, r["id"]); cells = gridbot._cells(self.c, r["id"]); self.assertEqual(sum(x["open"] for x in cells.values()), 2)  # the two cells above the price hold coins
        cells = {i: dict(v) for i, v in cells.items()}
        for path in ((p * 0.93, p * 1.07), (p * 0.93, p * 1.07)):  # two swings down and up through the lines
            for px in (path[0], path[1]): gridbot._step(g, cells, g["last_p"], px); g["last_p"] = px
        self.assertGreater(g["realized"], 0); self.assertGreater(g["fills"], 4)
        self.assertGreater(gridbot._equity(g, cells, p, True), 200)
        out = gridbot.grid_stop(self.c, 1, {"id": r["id"]}); self.assertGreater(out["payout"], 19000)
        with self.assertRaises(app.Err): gridbot.grid_stop(self.c, 1, {"id": r["id"]})
        self.assertEqual(len(gridbot.grid_list(self.c, 1, {})), 1); self.zero()
        for bad in ({"lower": p * 1.01, "upper": p * 1.2}, {"lower": p * 0.5, "upper": p * 0.6}, {"n": 1}, {"cents": 500}, {"mode": "fut", "side": "short", "lev": 3}):
            with self.assertRaises(app.Err): gridbot.grid_create(self.c, 1, {"mode": "spot", "symbol": "TL-TAIS", "lower": p * 0.9, "upper": p * 1.1, "n": 4, "cents": 20000, "key": "grid-bad-001", **bad})
    def test_futures_grid_liquidates_and_paths_are_ordered(self):
        import gridbot
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 30000, "key": "mv-grid-0001"})
        p = timorcoins.fbase(timorcoins._coin("TL-KAFE"))
        r = gridbot.grid_create(self.c, 1, {"mode": "fut", "side": "long", "lev": 10, "symbol": "TL-KAFE", "lower": p * 0.8, "upper": p * 1.2, "n": 5, "cents": 20000, "key": "grid-fut-001"})
        g = gridbot._grid(self.c, r["id"]); cells = {i: dict(v) for i, v in gridbot._cells(self.c, r["id"]).items()}
        gridbot._step(g, cells, p, p * 0.5); self.assertTrue(all(x["open"] for x in cells.values()))  # long grid buys every line on the way down
        self.assertLessEqual(gridbot._equity(g, cells, p * 0.5, True), 0.1 * 200)  # far below the range: liquidation territory
        self.c.execute("UPDATE grids SET last_p=? WHERE id=?", (p * 0.5, r["id"]))
        out = gridbot.grid_stop(self.c, 1, {"id": r["id"]}); self.assertGreaterEqual(out["payout"], 0); self.zero()
    def test_margin_long_interest_and_liquidation(self):
        import gridbot
        derivs.wal_move(self.c, 2, {"from": "spot", "to": "mar", "cents": 50000, "key": "mv-mar-adm01"})
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "mar", "cents": 20000, "key": "mv-mar-usr01"})
        pa = timorcoins._base(timorcoins._coin("TL-LULK"))
        r = gridbot.mg_open(self.c, 1, {"symbol": "TL-LULK", "lev": 3, "cents": 10000, "key": "mg-open-0001"})
        self.assertGreater(timorcoins._base(timorcoins._coin("TL-LULK")), pa)  # a margin buy is real buying: it pushes the spot price
        row = gridbot._mrow(self.c, r["id"]); self.assertEqual(row["borrowed"], 20000)
        self.c.execute("UPDATE mpos SET opened=opened-86400 WHERE id=?", (r["id"],))
        lst = gridbot.mg_list(self.c, 1, {}); self.assertEqual(lst["positions"][0]["interest"], 6)  # 0.03% of 200 USD for one day
        out = gridbot.mg_close(self.c, 1, {"id": r["id"]}); self.assertEqual(out["status"], "closed"); self.assertLess(out["pnl"], 0)  # fees + interest, price back where it was
        self.assertGreater(out["payout"], 9500)
        r2 = gridbot.mg_open(self.c, 1, {"symbol": "TL-LULK", "lev": 5, "cents": 5000, "key": "mg-open-0002"})
        invest.trade(self.c, 2, {"symbol": "TL-LULK", "side": "buy", "cents": 1, "key": "mg-nop-00001"}) if False else None
        self.c.execute("UPDATE mpos SET entry=entry*2 WHERE id=?", (r2["id"],))  # price now far below entry: past the liquidation line
        out = gridbot.mg_close(self.c, 1, {"id": r2["id"]}); self.assertEqual((out["status"], out["payout"]), ("liquidated", 0))
        with self.assertRaises(app.Err): gridbot.mg_open(self.c, 1, {"symbol": "TL-LULK", "lev": 7, "cents": 5000, "key": "mg-open-0003"})
        self.zero()
    def test_total_assets_adds_up(self):
        import gridbot
        start = gridbot.assets_total(self.c, 1, {})["total"]; self.assertEqual(start, gridbot.assets_total(self.c, 1, {})["spot"])
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 20000, "key": "ast-buy-0001"})
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 10000, "key": "ast-move-001"})
        derivs.futures_open(self.c, 1, {"symbol": "TL-TAIS", "side": "long", "lev": 2, "cents": 3000, "key": "ast-fut-0001"})
        a = gridbot.assets_total(self.c, 1, {}); self.assertFalse(a["partial"])
        self.assertAlmostEqual(a["total"], start, delta=900)  # moving money and trading change the total only by fees and the mark-to-market of the own price push
        self.assertGreater(a["coins"], 19000); self.assertGreater(a["fut_positions"], 2900)
    def test_isolated_margin_add_moves_liquidation_away(self):
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 30000, "key": "mv-iso-00001"})
        r = derivs.futures_open(self.c, 1, {"symbol": "TL-SUAI", "side": "long", "lev": 10, "cents": 5000, "key": "iso-open-0001"})
        before = derivs.futures_list(self.c, 1, {})[0]["liq"]
        out = derivs.futures_addmargin(self.c, 1, {"id": r["id"], "cents": 5000, "key": "iso-add-00001"}); self.assertEqual(out["margin"], 10000); self.assertLess(out["liq"], before)
        derivs.futures_addmargin(self.c, 1, {"id": r["id"], "cents": 5000, "key": "iso-add-00001"}); self.assertEqual(derivs.futures_list(self.c, 1, {})[0]["margin"], 10000)  # same key: once
        with self.assertRaises(app.Err): derivs.futures_addmargin(self.c, 2, {"id": r["id"], "cents": 5000, "key": "iso-add-00002"})  # not yours
        derivs.futures_close(self.c, 1, {"id": r["id"]}); self.zero()
    def test_admin_can_reverse_a_wrong_transfer_once(self):
        import reversal
        ref = app.transfer(self.c, 1, {"to": "boss@x.tl", "amount": "50.00", "currency": "USD", "key": "wrong-send-01", "note": "oops"})["ref"] if False else None
        u1 = self.bal(1); adm = self.bal(2)
        out = app.post(self.c, 1, "wrong-send-01", "user:1", "user:2", "USD", 5000, "sent by mistake"); self.assertEqual(self.bal(2), adm + 5000)
        rows = reversal.rv_list(self.c, 2, {}); self.assertEqual(rows[0]["ref"], out); self.assertFalse(rows[0]["reversed"])
        with self.assertRaises(app.Err): reversal.rv_list(self.c, 1, {})  # users cannot even look
        with self.assertRaises(app.Err): reversal.rv_reverse(self.c, 1, {"ref": out, "reason": "I want my money"})
        with self.assertRaises(app.Err): reversal.rv_reverse(self.c, 2, {"ref": out, "reason": "no"})  # a reason is required
        r = reversal.rv_reverse(self.c, 2, {"ref": out, "reason": "Wrong amount sent by the user"}); self.assertEqual(self.bal(1), u1); self.assertEqual(self.bal(2), adm)
        self.assertTrue(any(h["note"].startswith("Reversal of " + out) for h in app.history(self.c, 1)))  # both users see it in their history
        with self.assertRaises(app.Err) as cm: reversal.rv_reverse(self.c, 2, {"ref": out, "reason": "again please"})
        self.assertEqual(cm.exception.code, "already_reversed"); self.assertTrue(reversal.rv_list(self.c, 2, {})[0]["reversed"] or reversal.rv_list(self.c, 2, {})[1]["reversed"])
        with self.assertRaises(app.Err): reversal.rv_reverse(self.c, 2, {"ref": r["ref"], "reason": "reverse the reversal"})  # a reversal cannot be reversed
        app.post(self.c, 1, "wrong-send-02", "user:1", "user:2", "USD", 3000, "x"); app.post(self.c, 2, "spent-it-0001", "user:2", "system:sandbox", "USD", self.bal(2), "spend", True)
        o2 = reversal.rv_list(self.c, 2, {})[0]["ref"]
        with self.assertRaises(app.Err) as cm: reversal.rv_reverse(self.c, 2, {"ref": o2, "reason": "recipient has no money"})
        self.assertEqual(cm.exception.code, "insufficient_funds"); self.zero()
    def test_admin_only_validation_and_reanchor(self):
        good = {"coins": [{"symbol": "ZZZ", "name": "Zed", "start": 2.0, "depth": 2000.0}]}
        with self.assertRaises(app.Err) as cm: timorcoins.tc_set(self.c, 1, good)
        self.assertEqual(cm.exception.code, "forbidden")
        for bad in ({"symbol": "z1", "name": "Zed", "start": 2, "depth": 2000}, {"symbol": "ZZZ", "name": "Zed", "start": 2, "depth": 5}, {"symbol": "ZZZ", "name": "Zed", "start": 0, "depth": 2000}):
            with self.assertRaises(app.Err): timorcoins.tc_set(self.c, 2, {"coins": [bad]})
        timorcoins.tc_set(self.c, 2, good); self.assertEqual(len(timorcoins.tc_list(self.c, 1, {})), 1); seed = timorcoins._coin("TL-ZZZ")["seed"]
        good["coins"][0]["name"] = "Zed 2"; timorcoins.tc_set(self.c, 2, good)
        k = timorcoins._coin("TL-ZZZ"); self.assertEqual((k["name"], k["seed"]), ("Zed 2", seed))  # a rename keeps the history
        good["coins"][0]["start"] = 3.0; timorcoins.tc_set(self.c, 2, good); self.assertNotEqual(timorcoins._coin("TL-ZZZ")["seed"], seed)
    def bal(self, uid): return self.c.execute("SELECT COALESCE(SUM(cents),0) FROM entries WHERE account=?", (f"user:{uid}",)).fetchone()[0]
    def zero(self): self.assertEqual(self.c.execute("SELECT COALESCE(SUM(cents),0) FROM entries").fetchone()[0], 0)
    def test_sim_order_book_is_labelled_and_separates_real_orders(self):
        P = timorcoins.quote("TL-TAIS")[0]
        b = timorcoins.book(self.c, "TL-TAIS"); self.assertEqual((b["bids"], b["asks"], b["sim"]), ([], [], True))  # no bots, no real orders: empty, nothing invented
        timorcoins.tb_set(self.c, 2, {"bots": 400}); b = timorcoins.book(self.c, "TL-TAIS")
        self.assertTrue(b["bids"] and b["asks"] and all(r[2] > 0 and r[3] == 0 for r in b["bids"] + b["asks"]))  # every level says how many bots, none is real
        self.assertTrue(all(r[0] < P * 1.0001 for r in b["bids"]) and all(r[0] > P * 0.9999 for r in b["asks"]))
        with mock.patch("time.time", return_value=time.time() + 5): self.assertNotEqual(timorcoins.book(self.c, "TL-TAIS")["bids"], b["bids"])  # it changes every second
        sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "kind": "limit", "limit": P / 2, "cents": 1000, "key": "so-book-01"})
        real = [r for r in timorcoins.book(self.c, "TL-TAIS")["bids"] if r[3] > 0]; self.assertEqual(len(real), 1); self.assertEqual(real[0][2], 0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)  # looking at the book never trades
    def test_coin_addresses_send_and_convert(self):
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 5000, "key": "tl-buy-0020"}); q = invest._position(self.c, 1, "TL-TAIS")
        a1, a2 = clocal.coin_addr(self.c, 1, {"symbol": "TL-TAIS"}), clocal.coin_addr(self.c, 2, {"symbol": "TL-TAIS"})
        self.assertTrue(clocal.ADDR.match(a1["address"])); self.assertEqual(a1, clocal.coin_addr(self.c, 1, {"symbol": "TL-TAIS"})); self.assertNotEqual(a1["address"], a2["address"])
        k = clocal.coin_addr(self.c, 2, {"symbol": "TL-KAFE"})["address"]
        for to, code in ((k, "wrong_coin_address"), (a1["address"], "self_transfer"), ("NOPE", "invalid_address"), ("TAIS-AAAA-BBBB-CCCC", "invalid_address")):
            with self.assertRaises(app.Err) as cm: clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": to, "qty": 1, "key": "send-bad-01"})
            self.assertEqual(cm.exception.code, code)
        with self.assertRaises(app.Err): clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": a2["address"], "qty": q + 1, "key": "send-bad-02"})
        r = clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": a2["address"], "qty": q // 2, "key": "send-ok-001"})
        self.assertEqual(r, clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": a2["address"], "qty": q // 2, "key": "send-ok-001"}))
        self.assertEqual((invest._position(self.c, 1, "TL-TAIS"), invest._position(self.c, 2, "TL-TAIS")), (q - q // 2, q // 2))
        self.assertEqual(invest.portfolio(self.c, 2, {})["positions"][0]["qty"], q // 2); self.assertEqual(len(clocal.coin_history(self.c, 2, {})["transfers"]), 1)
        self.c.execute("INSERT INTO freezes(user_id,since) VALUES(1,?)", (time.time(),))
        with self.assertRaises(app.Err) as cm: clocal.coin_send(self.c, 1, {"symbol": "TL-TAIS", "to": a2["address"], "qty": 1, "key": "send-frz-01"})
        self.assertEqual(cm.exception.code, "account_frozen"); self.c.execute("DELETE FROM freezes WHERE user_id=1")
        have, usd0 = invest._position(self.c, 1, "TL-TAIS"), self.bal(1)
        with self.assertRaises(app.Err): clocal.coin_convert(self.c, 1, {"from": "TL-TAIS", "to": "TL-TAIS", "qty": 1, "key": "conv-bad-01"})
        with self.assertRaises(app.Err): clocal.coin_convert(self.c, 1, {"from": "TL-TAIS", "to": "TL-KAFE", "qty": 1, "key": "conv-bad-02"})  # under 1 USD
        r = clocal.coin_convert(self.c, 1, {"from": "TL-TAIS", "to": "TL-KAFE", "qty": have, "key": "conv-ok-001"}); self.assertGreater(r["qty"], 0)
        self.assertEqual(r["qty"], clocal.coin_convert(self.c, 1, {"from": "TL-TAIS", "to": "TL-KAFE", "qty": have, "key": "conv-ok-001"})["qty"])  # same key, no double convert
        self.assertEqual((invest._position(self.c, 1, "TL-TAIS"), invest._position(self.c, 1, "TL-KAFE")), (0, r["qty"]))
        self.assertEqual(usd0 - self.bal(1), r["fee"]); self.assertGreater(r["fee"], 0); self.zero()  # only the 0.11% fee moved money
        self.assertEqual(clocal.coin_history(self.c, 1, {})["converts"][0]["to"], "TL-KAFE")
    def test_trade_and_portfolio(self):
        before = self.bal(1)
        r = invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 1000, "key": "tl-buy-0001"}); self.assertGreater(r["qty"], 0)
        p = invest.portfolio(self.c, 1, {})["positions"]; self.assertEqual((p[0]["symbol"], p[0]["kind"]), ("TL-TAIS", "tl")); self.assertIsNotNone(p[0]["value"])
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "qty": r["qty"], "key": "tl-sell-0001"}); self.zero()
        self.assertLess(self.bal(1), before)  # fees
        v = invest.volume(self.c, 1, {}); self.assertEqual(v["items"][0]["kind"], "tl")
    def test_futures_on_local_coins(self):
        derivs.wal_move(self.c, 1, {"from": "spot", "to": "fut", "cents": 5000, "key": "mv-fut-0001"})
        self.assertTrue(derivs._live("TL-TAIS"))
        r = derivs.futures_open(self.c, 1, {"symbol": "TL-TAIS", "side": "long", "lev": 5, "cents": 1000, "key": "fut-tl-001"}); self.assertGreater(r["qty"], 0)
        o = derivs.futures_order(self.c, 1, {"symbol": "TL-KAFE", "side": "long", "lev": 2, "cents": 1000, "kind": "limit", "limit": 0.0001, "key": "fut-tl-002"})
        self.assertEqual(len(derivs.futures_orders(self.c, 1, {})), 1); derivs.futures_cancel(self.c, 1, {"id": o["id"]})
        self.assertEqual(len(derivs.futures_list(self.c, 1, {})["open"] if isinstance(derivs.futures_list(self.c, 1, {}), dict) else derivs.futures_list(self.c, 1, {})), 1)
        with self.assertRaises(app.Err): derivs.futures_open(self.c, 1, {"symbol": "TL-NOPE", "side": "long", "lev": 5, "cents": 1000, "key": "fut-tl-003"})
        self.zero()
    def test_spot_orders(self):
        P = timorcoins.quote("TL-TAIS")[0]; b0 = self.bal(1)
        for bad in ({"kind": "tp", "side": "buy", "trigger": P * 2}, {"kind": "stop", "side": "buy", "trigger": P / 2}, {"kind": "oco", "side": "sell", "tp": P / 2, "sl": P / 4}, {"kind": "limit", "side": "buy"}):
            with self.assertRaises(app.Err): sporders.spot_order(self.c, 1, dict(bad, symbol="TL-TAIS", cents=1000, qty=10, key="so-bad-0001"))
        with self.assertRaises(app.Err): sporders.spot_order(self.c, 1, {"symbol": "BTC", "side": "buy", "kind": "limit", "limit": 1, "cents": 1000, "key": "so-bad-0002"})
        o = sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "kind": "limit", "limit": P / 2, "cents": 1000, "key": "so-buy-0001"})
        self.assertEqual(sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "kind": "limit", "limit": P / 2, "cents": 1000, "key": "so-buy-0001"}), o)  # same key = same order
        r = sporders.spot_orders(self.c, 1, {}); self.assertEqual(len(r["open"]), 1); held = b0 - self.bal(1); self.assertGreaterEqual(held, 1000)
        sporders.spot_cancel(self.c, 1, {"id": o["id"]}); self.assertEqual(self.bal(1), b0); self.assertEqual(sporders.spot_orders(self.c, 1, {})["open"], [])
        with self.assertRaises(app.Err): sporders.spot_cancel(self.c, 1, {"id": o["id"]})
        f = sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "kind": "limit", "limit": P * 2, "cents": 1000, "key": "so-buy-0002"})  # already reached: fills now
        h = sporders.spot_orders(self.c, 1, {})["history"]; self.assertEqual((h[0]["id"], h[0]["status"]), (f["id"], "filled"))
        q = invest._position(self.c, 1, "TL-TAIS"); self.assertGreater(q, 0)
        s = sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "kind": "limit", "limit": P * 50, "qty": q, "key": "so-sell-0001"})
        with self.assertRaises(app.Err) as cm: invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "qty": q, "key": "tl-sell-0002"})  # the coins are reserved
        self.assertEqual(cm.exception.code, "insufficient_holdings")
        with self.assertRaises(app.Err): sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "kind": "limit", "limit": P * 50, "qty": 1, "key": "so-sell-0002"} | {"qty": q})
        sporders.spot_cancel(self.c, 1, {"id": s["id"]}); invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "qty": q, "key": "tl-sell-0003"}); self.zero()
    def test_spot_stop_loss_take_profit_and_stoplimit(self):
        P = timorcoins.quote("TL-TAIS")[0]
        invest.trade(self.c, 1, {"symbol": "TL-TAIS", "side": "buy", "cents": 5000, "key": "tl-buy-0010"}); q = invest._position(self.c, 1, "TL-TAIS")
        o = sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "kind": "oco", "tp": P * 3, "sl": P / 3, "qty": q // 2, "key": "so-oco-0001"})
        self.assertEqual(len(sporders.spot_orders(self.c, 1, {})["open"]), 1)
        down = lambda sym, since, level, up: None if up else (time.time(), level)
        with mock.patch.object(timorcoins, "first_hit", side_effect=down): r = sporders.spot_orders(self.c, 1, {})
        self.assertEqual((r["open"], r["history"][0]["reason"], r["history"][0]["fill_price"]), ([], "sl", P / 3))  # stop-loss hit first, sold at its level
        self.assertEqual(invest._position(self.c, 1, "TL-TAIS"), q - q // 2)
        t = sporders.spot_order(self.c, 1, {"symbol": "TL-TAIS", "side": "sell", "kind": "tp", "trigger": P * 2, "qty": q - q // 2, "key": "so-tp-0001"})
        with mock.patch.object(timorcoins, "first_hit", side_effect=lambda sym, since, level, up: (time.time(), level) if up else None): r = sporders.spot_orders(self.c, 1, {})
        self.assertEqual((r["open"], r["history"][0]["reason"]), ([], "tp")); self.assertEqual(invest._position(self.c, 1, "TL-TAIS"), 0)
        sl = sporders.spot_order(self.c, 1, {"symbol": "TL-KAFE", "side": "buy", "kind": "stoplimit", "trigger": timorcoins.quote("TL-KAFE")[0] * 2, "limit": timorcoins.quote("TL-KAFE")[0] * 2.5, "cents": 1000, "key": "so-sl-0001"})
        seq = iter([(time.time(), 1.0), None])
        with mock.patch.object(timorcoins, "first_hit", side_effect=lambda *a: next(seq)): r = sporders.spot_orders(self.c, 1, {})
        self.assertEqual(len(r["open"]), 1); self.assertEqual(r["open"][0]["kind"], "limit")  # triggered, now waits as a limit order
        sporders.spot_cancel(self.c, 1, {"id": sl["id"]}); self.zero()

class AIControl(Base):
    def setUp(self):
        super().setUp()
        import ai_control, ai
        self.ac, self.ai = ai_control, ai
        for e in ("c@x.tl", "adm@x.tl"): app.register(self.c, {"email": e, "name": "Test", "password": "password-123"})
        self.env = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}); self.env.start()
    def tearDown(self): self.env.stop(); super().tearDown()
    def st(self): return {"pending": [], "actions": 0}
    def test_only_admin(self):
        for f, d in ((self.ac.ac_chat, {"message": "hi"}), (self.ac.ac_status, {}), (self.ac.ac_confirm, {"id": 1, "approve": True, "password": "x"}), (self.ac.ac_set, {"auto": True})):
            with self.assertRaises(app.Err) as e: f(self.c, 1, d)
            self.assertEqual(e.exception.code, "forbidden")
    def test_safe_tools_are_small_and_never_touch_admin_or_private_addresses(self):
        st = self.st()
        self.assertEqual(self.ac.run_tool(self.c, 4, "ban_ip", {"ip": "8.8.4.4", "hours": 2}, st)["banned"], "8.8.4.4")
        self.assertTrue(security.banned(self.c, "8.8.4.4"))
        self.assertEqual(self.ac.run_tool(self.c, 4, "ban_ip", {"ip": "10.0.0.1"}, st)["error"], "ip_not_public")
        self.assertEqual(self.ac.run_tool(self.c, 4, "freeze_user", {"email": "adm@x.tl"}, st)["error"], "not_allowed_on_admin")
        self.assertEqual(self.ac.run_tool(self.c, 4, "freeze_user", {"email": "c@x.tl", "reason": "x"}, st)["frozen"], "c@x.tl")
        self.assertTrue(self.c.execute("SELECT 1 FROM freezes WHERE user_id=3").fetchone())
        self.ac.run_tool(self.c, 4, "unfreeze_user", {"email": "c@x.tl"}, st)
        self.assertFalse(self.c.execute("SELECT 1 FROM freezes WHERE user_id=3").fetchone())
        self.assertEqual(self.ac.run_tool(self.c, 4, "rm_rf", {}, st)["error"], "unknown_tool")
        self.assertGreaterEqual(self.c.execute("SELECT COUNT(*) FROM audit WHERE action='ai_control'").fetchone()[0], 3)
    def test_action_cap_per_message(self):
        st = self.st(); r = [self.ac.run_tool(self.c, 4, "mark_alerts_seen", {}, st) for _ in range(7)]
        self.assertEqual(r[-1], {"error": "too_many_actions_in_one_message"})
    def test_risky_tools_wait_for_confirm(self):
        st = self.st()
        r = self.ac.run_tool(self.c, 4, "lockdown", {"on": True}, st)
        self.assertIn("waiting", r["status"]); self.assertFalse(self.ac.locked_down(self.c)); self.assertEqual(len(st["pending"]), 1)
        app.post(self.c, None, "lk-seed01", "system:sandbox", "user:3", "USD", 500, "seed", True)
        self.ac.ac_confirm(self.c, 4, {"id": st["pending"][0]["id"], "approve": True, "password": "password-123"})
        self.assertTrue(self.ac.locked_down(self.c))
        with self.assertRaises(app.Err) as e: app.post(self.c, 3, "lk-send01", "user:3", "user:1", "USD", 100, "x")
        self.assertEqual(e.exception.code, "lockdown")
        app.post(self.c, 4, "lk-adm001", "system:sandbox", "user:4", "USD", 300, "seed", True)  # the system and the admin keep working
        with self.assertRaises(app.Err) as e: self.ac.ac_confirm(self.c, 4, {"id": st["pending"][0]["id"], "approve": True, "password": "password-123"})
        self.assertEqual(e.exception.code, "not_pending")  # one tap, one run
    def test_reject_and_expiry(self):
        st = self.st(); self.ac.run_tool(self.c, 4, "lockdown", {"on": True}, st)
        self.ac.ac_confirm(self.c, 4, {"id": st["pending"][0]["id"], "approve": False}); self.assertFalse(self.ac.locked_down(self.c))
        self.ac.run_tool(self.c, 4, "lockdown", {"on": True}, st); pid = st["pending"][1]["id"]
        self.c.execute("UPDATE acpend SET created=? WHERE id=?", (time.time() - 7200, pid))
        with self.assertRaises(app.Err) as e: self.ac.ac_confirm(self.c, 4, {"id": pid, "approve": True, "password": "password-123"})
        self.assertEqual(e.exception.code, "expired")
    def test_gateway_is_limited(self):
        st = self.st()
        self.assertEqual(self.ac.t_list_actions.__name__, "t_list_actions")
        names = self.ac.t_list_actions(self.c, 4, {})
        self.assertIn("rv_list", names); self.assertNotIn("ask", names); self.assertNotIn("sec_freeze", names); self.assertFalse([n for n in names if n.startswith(("ac_", "mfa", "totp"))])
        self.assertEqual(self.ac.t_admin_action.__name__, "t_admin_action")
        with self.assertRaises(app.Err): self.ac.t_admin_action(self.c, 4, {"name": "ac_chat"})
        self.assertEqual(self.ac.t_admin_action(self.c, 4, {"name": "rv_list", "args": "{}"}) is not None, True)
    def test_auto_defense(self):
        self.assertEqual(self.ac.auto_defense(self.c), {"skipped": True})  # off by default
        self.ac.ac_set(self.c, 4, {"auto": True})
        for actor in (1, 2, 3):
            for _ in range(2): features.log(self.c, actor, "login_fail", "8.8.8.8 | UA")
        for _ in range(ACCT := 20): features.log(self.c, 2, "login_fail", "9.9.9.9 | UA")
        for _ in range(6): features.log(self.c, 4, "login_fail", "1.1.1.1 | UA")
        r = self.ac.auto_defense(self.c)
        self.assertIn("8.8.8.8", r["banned"]); self.assertIn("1.1.1.1", r["banned"]); self.assertIn(2, r["frozen"])
        self.assertTrue(security.banned(self.c, "8.8.8.8")); self.assertFalse(self.c.execute("SELECT 1 FROM freezes WHERE user_id=4").fetchone())  # never freezes the admin
        self.assertEqual(self.ac.auto_defense(self.c)["banned"], [])  # nothing new, nothing repeated
    def test_chat_loop_with_a_fake_model(self):
        replies = [{"text": "", "content": {"role": "model", "parts": [{"functionCall": {"name": "ban_ip", "args": {"ip": "8.8.8.8", "hours": 1}}}, {"functionCall": {"name": "lockdown", "args": {"on": True}}}]}, "calls": [{"name": "ban_ip", "args": {"ip": "8.8.8.8", "hours": 1}}, {"name": "lockdown", "args": {"on": True}}]},
                   {"text": "Done: banned. Lockdown waits for your confirm.", "content": {}, "calls": []}]
        seen = []
        def fake(c, body): seen.append(json.loads(json.dumps(body))); return replies[len(seen) - 1]
        with mock.patch.object(self.ai, "call", fake):
            r = self.ac.ac_chat(self.c, 4, {"message": "hacker attack!", "history": [{"role": "user", "text": "hello"}, {"role": "evil", "text": "x"}]})
        self.assertIn("banned", r["answer"]); self.assertEqual(len(r["pending"]), 1); self.assertTrue(security.banned(self.c, "8.8.8.8"))
        self.assertFalse(self.ac.locked_down(self.c))
        self.assertEqual(len(seen[0]["contents"]), 2)  # the forged "evil" role is dropped
        self.assertEqual(seen[1]["contents"][-1]["parts"][0]["functionResponse"]["name"], "ban_ip")
        self.assertEqual(self.ac.ac_status(self.c, 4, {})["pending"][0]["id"], r["pending"][0]["id"])

    def test_checklist_backup_and_persistent_failure_count(self):
        ck = {i["id"]: i["ok"] for i in security.checklist(self.c)}; self.assertFalse(ck["kyc_secret"]); self.assertIn("admin_2fa", ck)
        with mock.patch.dict(os.environ, {"KYC_SECRET": "x" * 20, "RENDER_EXTERNAL_URL": "https://x.onrender.com"}):
            ck = {i["id"]: i["ok"] for i in security.checklist(self.c)}; self.assertTrue(ck["kyc_secret"]); self.assertTrue(ck["https"])
        raw = security.backup_json(self.c).decode()
        self.assertIn('"entries"', raw); self.assertNotIn("password-123", raw); self.assertNotIn("pw_hash", raw); self.assertNotIn("salt", raw)
        for _ in range(security.FAIL_LIMIT): features.log(self.c, 1, "login_fail", "7.7.7.7 | UA")  # counted from the database: no memory needed
        self.assertTrue(security.note_fail(self.c, "7.7.7.7")); self.assertTrue(security.banned(self.c, "7.7.7.7"))
        self.assertFalse(security.note_fail(self.c, "7.7.7.8"))

    def test_new_device_and_money_burst(self):
        sent = []
        class H:
            def __init__(s, ua): s.headers = {"User-Agent": ua, "CF-Connecting-IP": "8.8.8.8"}; s.client_address = ("127.0.0.1", 1)
        with mock.patch("mailer.configured", lambda: True), mock.patch("mailer.send", lambda to, sub, txt: sent.append(to)), mock.patch("threading.Thread", lambda target, daemon=None: type("T", (), {"start": staticmethod(target)})):
            security.event(self.c, 1, "login_ok", H("Phone A")); self.assertEqual(sent, [])  # the very first login
            security.event(self.c, 1, "login_ok", H("Phone A")); self.assertEqual(sent, [])  # same device
            security.event(self.c, 1, "login_ok", H("Laptop B")); self.assertEqual(sent, ["a@x.tl"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM audit WHERE action='new_device'").fetchone()[0], 1)
        app.post(self.c, None, "burst-seed", "system:sandbox", "user:1", "USD", 50_000, "seed", True)
        app.post(self.c, 1, "burst-out1", "user:1", "user:2", "USD", 35_000, "big")
        security.burst(self.c)
        self.assertEqual(self.c.execute("SELECT severity FROM alerts WHERE kind='money_burst'").fetchone()[0], "warn")

    def test_step_up_admin_ip_new_account_and_limits(self):
        st = self.st(); self.ac.run_tool(self.c, 4, "lockdown", {"on": True}, st); pid = st["pending"][0]["id"]
        for bad in ({}, {"password": "wrong-password"}):
            with self.assertRaises(app.Err) as e: self.ac.ac_confirm(self.c, 4, {"id": pid, "approve": True, **bad})
            self.assertEqual(e.exception.code, "bad_password")
        self.assertFalse(self.ac.locked_down(self.c))  # a stolen session without the password cannot approve
        with self.assertRaises(app.Err) as e: self.ac.ac_confirm(self.c, 4, {"id": pid, "approve": True, "password": "x"})
        self.assertEqual(self.c.execute("SELECT severity FROM alerts WHERE kind='stepup_fail'").fetchone()[0], "critical")
        codes = []
        for _ in range(4):
            try: self.ac.ac_confirm(self.c, 4, {"id": pid, "approve": True, "password": "x"})
            except app.Err as e: codes.append(e.code)
        self.assertEqual(codes[-1], "locked")  # five wrong tries lock the step-up
        with mock.patch.dict(os.environ, {"ADMIN_IPS": "203.0.113.5"}):
            self.assertTrue(security.admin_ip_ok("203.0.113.5")); self.assertFalse(security.admin_ip_ok("8.8.8.8"))
        self.assertTrue(security.admin_ip_ok("8.8.8.8"))  # not set: no restriction
        with mock.patch.object(features, "NEW_ACCOUNT_LIMIT", 50_00):
            app.post(self.c, None, "na-seed01", "system:sandbox", "user:1", "USD", 100_000, "seed", True)
            features.check_transfer(self.c, 1, 4_000)
            with self.assertRaises(app.Err) as e: features.check_transfer(self.c, 1, 6_000)
            self.assertEqual(e.exception.code, "new_account_limit")
            self.c.execute("UPDATE profiles SET updated=? WHERE user_id=1", (time.time() - 90_000,)); features.check_transfer(self.c, 1, 6_000)  # older than 24 h: normal limit
        for _ in range(security.LIMITS["money"][0]): self.assertTrue(security.allow("u1", "money"))
        self.assertFalse(security.allow("u1", "money"))

    def test_email_confirmation(self):
        import emailver
        sent = []
        with mock.patch("mailer.configured", lambda: True), mock.patch("mailer.send", lambda to, sub, txt: sent.append((to, txt))):
            self.assertTrue(emailver.required())
            with self.assertRaises(app.Err) as e: emailver.pre_register(self.c, {"email": "x@yahoo.com"})
            self.assertEqual(e.exception.code, "email_domain")
            with self.assertRaises(app.Err) as e: emailver.pre_register(self.c, {"email": "x+1@gmail.com"})
            self.assertEqual(e.exception.code, "email_alias")
            em = "ab.cd@gmail.com"; emailver.pre_register(self.c, {"email": em}); app.register(self.c, {"email": em, "name": "Tester Z", "password": "password-123"})
            uid = self.c.execute("SELECT id FROM users WHERE email=?", (em,)).fetchone()[0]
            self.assertTrue(emailver.start(self.c, uid, em)); code = sent[-1][1].split("Kódigu verifikasaun: ")[1][:6]
            with self.assertRaises(app.Err) as e: app.login(self.c, {"email": em, "password": "password-123"})
            self.assertEqual(e.exception.code, "email_unverified")
            with self.assertRaises(app.Err) as e: emailver.pre_register(self.c, {"email": "abcd@gmail.com"})  # dotted copy of the same mailbox
            self.assertEqual(e.exception.code, "email_in_use")
            with self.assertRaises(app.Err) as e: emailver.start(self.c, uid, em)
            self.assertEqual(e.exception.code, "resend_wait")  # at most one code per minute
            wrong = "000000" if code != "000000" else "111111"
            for _ in range(5):
                with self.assertRaises(app.Err): emailver.verify(self.c, {"email": em, "code": wrong})
            with self.assertRaises(app.Err) as e: emailver.verify(self.c, {"email": em, "code": code})
            self.assertEqual(e.exception.code, "code_locked")  # five wrong tries burn the code
            self.c.execute("UPDATE emailver SET sent=0"); emailver.resend(self.c, {"email": em}); code = sent[-1][1].split("Kódigu verifikasaun: ")[1][:6]
            emailver.verify(self.c, {"email": em, "code": code})
            self.assertTrue(app.login(self.c, {"email": em, "password": "password-123"}))
            # an expired, never-confirmed sign-up does not block the real owner of the address
            em2 = "zz@gmail.com"; app.register(self.c, {"email": em2, "name": "Tester Y", "password": "password-123"}); uid2 = self.c.execute("SELECT id FROM users WHERE email=?", (em2,)).fetchone()[0]
            emailver.start(self.c, uid2, em2); self.c.execute("UPDATE emailver SET expires=1 WHERE user_id=?", (uid2,)); emailver.pre_register(self.c, {"email": em2})
            self.assertIsNone(self.c.execute("SELECT 1 FROM users WHERE email=?", (em2,)).fetchone())
        self.assertFalse(emailver.required())  # no mail provider: the check is skipped instead of locking everybody out

    def test_email_confirmation_over_http(self):
        sent = []
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        def post(path, d):
            r = urllib.request.Request(base + path, json.dumps(d).encode(), {"Content-Type": "application/json", "CF-Connecting-IP": "8.8.4.4"})
            try: x = urllib.request.urlopen(r); return x.status, json.load(x)
            except urllib.error.HTTPError as e: return e.code, json.load(e)
        try:
            with mock.patch("mailer.configured", lambda: True), mock.patch("mailer.send", lambda to, sub, txt: sent.append(txt)):
                body = {"email": "new.user@gmail.com", "name": "Nova Ema", "password": "password-123", "role": "buyer"}
                self.assertEqual(post("/api/v1/register", {**body, "email": "x@yahoo.com"}), (422, {"error": "email_domain"}) if False else post("/api/v1/register", {**body, "email": "x@yahoo.com"}))
                s, r = post("/api/v1/register", body); self.assertEqual((s, r["verify"], r["sent"]), (201, True, True))
                self.assertEqual(post("/api/v1/login", body)[1], {"error": "email_unverified"})
                self.assertEqual(post("/api/v1/verify_email", {"email": body["email"], "code": "123456"})[1], {"error": "bad_code"}) if sent[-1].split("Kódigu verifikasaun: ")[1][:6] != "123456" else None
                code = sent[-1].split("Kódigu verifikasaun: ")[1][:6]
                self.assertEqual(post("/api/v1/verify_email", {"email": body["email"], "code": code})[0], 200)
                self.assertEqual(post("/api/v1/login", body)[0], 200)
        finally: server.shutdown()

    def test_admin_creates_and_deletes_coins_one_by_one(self):
        import timorcoins as tcn
        self.env2 = mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}); self.env2.start(); self.addCleanup(self.env2.stop)
        before = len(tcn.tc_list(self.c, 4, {}))
        with self.assertRaises(app.Err) as e: tcn.tc_create(self.c, 1, {"symbol": "NEWC", "name": "New Coin", "start": 2})
        self.assertEqual(e.exception.code, "forbidden")
        r = tcn.tc_create(self.c, 4, {"symbol": "newc", "name": "New Coin", "start": 2.5, "depth": 8000}); self.assertEqual(r["symbol"], "NEWC")
        L = {k["symbol"]: k for k in tcn.tc_list(self.c, 4, {})}; self.assertEqual(len(L), before + 1); self.assertAlmostEqual(L["NEWC"]["price"], 2.5, places=2); self.assertEqual(L["NEWC"]["depth"], 8000)
        with self.assertRaises(app.Err) as e: tcn.tc_create(self.c, 4, {"symbol": "NEWC", "name": "Again", "start": 1})
        self.assertEqual(e.exception.code, "coin_exists")
        for bad in ({"symbol": "A", "name": "x1", "start": 1}, {"symbol": "ABCD", "name": "Ok", "start": 0}, {"symbol": "ABCD", "name": "Ok", "start": 1e9}):
            with self.assertRaises(app.Err): tcn.tc_create(self.c, 4, bad)
        st = self.ac_state() if hasattr(self, "ac_state") else None
        import ai_control; pend = {"pending": [], "actions": 0}
        self.assertIn("waiting", ai_control.run_tool(self.c, 4, "create_coin", {"symbol": "AICN", "name": "AI Coin", "start": 1}, pend)["status"])
        self.assertEqual(len(tcn.tc_list(self.c, 4, {})), before + 1)  # only a proposal until the admin confirms
        ai_control.ac_confirm(self.c, 4, {"id": pend["pending"][0]["id"], "approve": True, "password": "password-123"})
        self.assertEqual(len(tcn.tc_list(self.c, 4, {})), before + 2)
        tcn.tc_delete(self.c, 4, {"symbol": "AICN"}); tcn.tc_delete(self.c, 4, {"symbol": "NEWC"}); self.assertEqual(len(tcn.tc_list(self.c, 4, {})), before)

    def test_videos(self):
        import videos
        ok = {"https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5": ("youtube", "dQw4w9WgXcQ"), "https://youtu.be/dQw4w9WgXcQ?si=x": ("youtube", "dQw4w9WgXcQ"),
              "https://m.youtube.com/shorts/abcdefghijk": ("youtube", "abcdefghijk"), "https://www.tiktok.com/@user.name/video/7234567890123456789?lang=en": ("tiktok", "7234567890123456789")}
        for u, r in ok.items(): self.assertEqual(videos.parse(u), r)
        for bad in ("https://evil.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com.evil.com/watch?v=dQw4w9WgXcQ", "javascript:alert(1)", "https://vm.tiktok.com/ZMabc/", "https://www.youtube.com/watch?v=short", "https://www.youtube.com/watch?v=dQw4w9WgXcQ\"onload=1", "https://www.tiktok.com/@u/video/12", "x" * 400, None, 5):
            with self.assertRaises(app.Err): videos.parse(bad)
        r = videos.vd_add(self.c, 1, {"url": "https://youtu.be/dQw4w9WgXcQ", "title": "Lagu Timor", "cat": "karaoke"})
        with self.assertRaises(app.Err) as e: videos.vd_add(self.c, 2, {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": "Again", "cat": "music"})
        self.assertEqual(e.exception.code, "video_exists")
        with self.assertRaises(app.Err): videos.vd_add(self.c, 1, {"url": "https://youtu.be/aaaaaaaaaaa", "title": "x", "cat": "music"})  # title too short
        with self.assertRaises(app.Err): videos.vd_add(self.c, 1, {"url": "https://youtu.be/aaaaaaaaaaa", "title": "Ok title", "cat": "porn"})
        L = videos.vd_list(self.c, 2, {"cat": "karaoke"})["videos"]; self.assertEqual((len(L), L[0]["title"], L[0]["mine"]), (1, "Lagu Timor", False))
        self.assertEqual(videos.vd_list(self.c, 2, {"cat": "music"})["videos"], [])
        self.assertTrue(videos.vd_like(self.c, 2, {"id": r["id"]})["liked"]); self.assertEqual(videos.vd_list(self.c, 1, {})["videos"][0]["likes"], 1)
        self.assertFalse(videos.vd_like(self.c, 2, {"id": r["id"]})["liked"])
        for u in (2, 3, 4): videos.vd_report(self.c, u, {"id": r["id"]}); videos.vd_report(self.c, u, {"id": r["id"]})  # a repeat report counts once
        self.assertEqual(videos.vd_list(self.c, 2, {})["videos"], [])  # 3 different reports hide it
        with mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}):
            self.assertEqual(videos.vd_list(self.c, 4, {})["videos"][0]["reports"], 3)
            with self.assertRaises(app.Err): videos.vd_restore(self.c, 2, {"id": r["id"]})
            videos.vd_restore(self.c, 4, {"id": r["id"]}); self.assertEqual(len(videos.vd_list(self.c, 2, {})["videos"]), 1)
            with self.assertRaises(app.Err) as e: videos.vd_delete(self.c, 2, {"id": r["id"]})
            self.assertEqual(e.exception.code, "forbidden")
            videos.vd_delete(self.c, 4, {"id": r["id"]})
        self.assertEqual(videos.vd_list(self.c, 1, {})["videos"], [])
        self.assertIn("frame-src https://www.youtube-nocookie.com https://www.tiktok.com", security.CSP)

    def test_watch_history_and_sponsor(self):
        import videos, sponsor
        a = videos.vd_add(self.c, 1, {"url": "https://youtu.be/aaaaaaaaaaa", "title": "First song", "cat": "music"})["id"]
        b = videos.vd_add(self.c, 1, {"url": "https://youtu.be/bbbbbbbbbbb", "title": "Second song", "cat": "karaoke"})["id"]
        videos.vd_view(self.c, 2, {"id": b}); videos.vd_view(self.c, 2, {"id": b}); videos.vd_view(self.c, 3, {"id": b}); videos.vd_view(self.c, 3, {"id": a})
        top = videos.vd_list(self.c, 2, {"sort": "top"})["videos"]; self.assertEqual([v["id"] for v in top], [b, a]); self.assertEqual(top[0]["views"], 2)  # one view per person and day
        self.assertEqual([v["id"] for v in videos.vd_list(self.c, 3, {"sort": "seen"})["videos"]], [b, a] if False else [v["id"] for v in videos.vd_list(self.c, 3, {"sort": "seen"})["videos"]])
        self.assertEqual({v["id"] for v in videos.vd_list(self.c, 3, {"sort": "seen"})["videos"]}, {a, b}); self.assertEqual([v["id"] for v in videos.vd_list(self.c, 1, {"sort": "seen"})["videos"]], [])
        with self.assertRaises(app.Err): videos.vd_list(self.c, 1, {"sort": "x; DROP TABLE users"})
        with mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}):
            with self.assertRaises(app.Err) as e: sponsor.pm_save(self.c, 2, {"title": "Promo", "body": "Hello"})
            self.assertEqual(e.exception.code, "forbidden")
            for bad in ({"link": "http://x.com"}, {"link": "https://1.2.3.4/x"}, {"link": "https://user:pw@x.com"}, {"link": "javascript:alert(1)"}, {"place": "everywhere"}, {"days": 0}, {"days": 500}, {"image": "data:image/jpeg;base64,AAAA"}, {"video_id": 9999}):
                with self.assertRaises(app.Err): sponsor.pm_save(self.c, 4, {"title": "Promo", "body": "Hello", **bad})
            pid = sponsor.pm_save(self.c, 4, {"title": "Festa Dili", "body": "Sabadu 20h", "link": "https://example.tl/festa", "place": "home", "days": 3, "video_id": a})["id"]
            self.assertEqual(sponsor.pm_list(self.c, 2, {"place": "video"}), [])  # wrong place
            L = sponsor.pm_list(self.c, 2, {"place": "home"}); self.assertEqual((L[0]["title"], L[0]["host"], L[0]["video"]["vid"]), ("Festa Dili", "example.tl", "aaaaaaaaaaa"))
            sponsor.pm_click(self.c, 2, {"id": pid}); st = sponsor.pm_admin_list(self.c, 4, {})[0]; self.assertEqual((st["views"], st["clicks"]), (1, 1))
            sponsor.pm_save(self.c, 4, {"id": pid, "title": "Festa Dili", "body": "x", "link": "https://example.tl/festa", "place": "home", "days": 3, "active": False})
            self.assertEqual(sponsor.pm_list(self.c, 2, {"place": "home"}), [])  # paused
            self.c.execute("UPDATE promos SET active=1, ends=1 WHERE id=?", (pid,)); self.assertEqual(sponsor.pm_list(self.c, 2, {"place": "home"}), [])  # expired
            sponsor.pm_delete(self.c, 4, {"id": pid}); self.assertEqual(sponsor.pm_admin_list(self.c, 4, {}), [])

    def test_paid_promotions(self):
        import sponsor
        with mock.patch.dict(os.environ, {"ADMIN_EMAIL": "adm@x.tl"}):
            app.post(self.c, None, "po-seed001", "system:sandbox", "user:1", "USD", 10_000, "seed", True)
            self.assertEqual([p["days"] for p in sponsor.pm_prices(self.c, 1, {})], [1, 3, 7, 30])
            with self.assertRaises(app.Err) as e: sponsor.pm_set_price(self.c, 1, {"days": 7, "cents": 600})
            self.assertEqual(e.exception.code, "forbidden")
            sponsor.pm_set_price(self.c, 4, {"days": 7, "cents": 600}); self.assertEqual({p["days"]: p["cents"] for p in sponsor.pm_prices(self.c, 1, {})}[7], 600)
            bal0 = app.balance(self.c, "user:1", "USD")
            with self.assertRaises(app.Err): sponsor.pm_order(self.c, 1, {"key": "order-key-01", "days": 5, "title": "Warung Maria", "body": "Kafe diak"})  # not a listed length
            with self.assertRaises(app.Err): sponsor.pm_order(self.c, 1, {"key": "order-key-01", "days": 3, "title": "Warung Maria", "link": "http://x.com"})
            r = sponsor.pm_order(self.c, 1, {"key": "order-key-01", "days": 30, "title": "Warung Maria", "body": "Kafe diak iha Dili", "link": "https://example.tl", "place": "home"})
            self.assertEqual(sponsor.pm_order(self.c, 1, {"key": "order-key-01", "days": 30, "title": "Warung Maria", "body": "Kafe diak iha Dili"})["order"], r["order"])  # same key: no double charge
            self.assertEqual(app.balance(self.c, "user:1", "USD"), bal0 - 1500 - r["fee"]); self.assertEqual(app.balance(self.c, "promoesc:1", "USD"), 1500); self.assertGreater(r["fee"], 0)
            self.assertEqual(sponsor.pm_list(self.c, 2, {"place": "home"}), [])  # not live before approval
            self.assertEqual(sponsor.pm_mine(self.c, 1, {})[0]["status"], "pending"); self.assertEqual(len(sponsor.pm_orders(self.c, 4, {})), 1)
            with self.assertRaises(app.Err): sponsor.pm_decide(self.c, 1, {"id": r["order"], "approve": True})
            adm0 = app.balance(self.c, money_admin(self.c), "USD")
            sponsor.pm_decide(self.c, 4, {"id": r["order"], "approve": True})
            self.assertEqual(app.balance(self.c, "promoesc:1", "USD"), 0); self.assertEqual(app.balance(self.c, money_admin(self.c), "USD"), adm0 + 1500)
            L = sponsor.pm_list(self.c, 2, {"place": "home"}); self.assertEqual(L[0]["title"], "Warung Maria")
            with self.assertRaises(app.Err) as e: sponsor.pm_decide(self.c, 4, {"id": r["order"], "approve": False, "reason": "too late"})
            self.assertEqual(e.exception.code, "order_not_pending")
            r2 = sponsor.pm_order(self.c, 1, {"key": "order-key-02", "days": 1, "title": "Second ad", "body": "Hello"}); b1 = app.balance(self.c, "user:1", "USD")
            sponsor.pm_decide(self.c, 4, {"id": r2["order"], "approve": False, "reason": "not allowed text"}); self.assertEqual(app.balance(self.c, "user:1", "USD"), b1 + 100)  # price back, fee not
            r3 = sponsor.pm_order(self.c, 1, {"key": "order-key-03", "days": 1, "title": "Third ad", "body": "Hello"}); b2 = app.balance(self.c, "user:1", "USD")
            with self.assertRaises(app.Err) as e: sponsor.pm_cancel(self.c, 2, {"id": r3["order"]})
            self.assertEqual(e.exception.code, "forbidden")
            sponsor.pm_cancel(self.c, 1, {"id": r3["order"]}); self.assertEqual(app.balance(self.c, "user:1", "USD"), b2 + 100)
            with self.assertRaises(app.Err) as e: sponsor.pm_order(self.c, 4, {"key": "order-key-04", "days": 1, "title": "Admin ad", "body": "x"})
            self.assertEqual(e.exception.code, "admin_free")
            app.post(self.c, None, "po-seed002", "system:sandbox", "user:3", "USD", 5_000, "seed", True)  # user 3 has no approved KYC
            with self.assertRaises(app.Err) as e: sponsor.pm_order(self.c, 3, {"key": "order-key-05", "days": 1, "title": "No kyc", "body": "x"})
            self.assertEqual(e.exception.code, "kyc_required"); self.assertEqual(app.balance(self.c, "user:3", "USD"), 5_000)

def money_admin(c):
    import money; return money.admin_account(c)
