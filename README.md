# TIMOR PAY - fundasaun (sandbox)

Presiza Python 3.9+ (la presiza instala buat seluk).

    python app.py                                   # loke http://127.0.0.1:8000
    python app.py test-credit email@ezemplu.tl 5000 # USD 50 teste (la'os osan loos)
    python -m unittest -v

## Iha ona
Rejistu, login/logout, bloqueiu depois sala dala 5, livru double-entry ne'ebé la bele muda,
transferénsia interna ho idempotency, istória, lian 4 (menu prinsipál).

## Seidauk iha
Verifikasaun email/SMS, reset password, MFA, KYC, profile, admin, depózitu/levantamentu, FX,
transferénsia internasionál, kartaun, QR, aplikasaun Android/iOS, PostgreSQL, rate limiting, HTTPS.

## La bele uza ho osan loos
Uluk presiza autorizasaun (BCTL), parseiru banku/pagamentu, revizaun seguransa no legál.

## Versaun 0.2
Aumenta: profile/KYC (dadus deit, la iha upload dokumentu), painél admin, limite USD 500 kada 24h,
troka password, extratu CSV, logo. Admin kria husi variável ADMIN_EMAIL no ADMIN_PASSWORD (10+).
Admin mak aprova KYC no aumenta saldu teste. KYC ne'e demo: uza dadus falsu de'it.

## Versaun 0.3
Pedidu pagamentu ho link (selu dala ida deit, valido loron 7), notifikasaun iha aplikasaun, tiket suporte.

## Versaun 0.4: PostgreSQL
Hatama variável DATABASE_URL atu uza PostgreSQL; la iha, uza SQLite (presiza `pip install -r requirements.txt` ba PostgreSQL deit).
Atenção: teste (unittest) hamoos tabela hotu; labele hala'o ho DATABASE_URL produsaun.

## Versaun 0.5
QR ba link pagamentu (skan ho kámera telemóvel), manifest atu aumenta ba home screen, relatóriu admin CSV.

## Versaun 0.6
Dezeñu foun: meny iha kraik, tombol ba servisu hotu (sira seidauk ativu hatudu klaru), mode naroman/nakukun.

## Versaun 0.8
Merkadu (osan rai iha escrow), kuriér, chat privadu, video call (WebRTC; rede balu presiza servidor TURN, seidauk iha).

## Versaun 0.9
Script no logo agora iha index.html laran. Preview foto, butaun mikrofone/kámera, mensajen erru video. TURN opsionál: TURN_URL, TURN_USER, TURN_PASS.
Fa'an sasán: la presiza KYC (sandbox). Sosa no kuriér sei presiza.

## Versaun 1.0
Tipu konta: sosa-na'in, fa'an-na'in, kuriér (hili iha rejistu; konta tuan hili iha Profile).

## Versaun 1.1
Kategoria 11 no buka sasán.

## Versaun 1.2
Protesaun: kódigu entrega, rejistu foti sasán, keixa (admin deside).

## Versaun 1.3
Asistente AI (Gemini). Variável: GEMINI_API_KEY (opsionál GEMINI_MODEL). Presiza KYC aprovadu; limite pergunta 20 iha oras ida.

## Versaun 1.4
2FA ho authenticator (TOTP) + kódigu rekuperasaun. Admin lakon telemóvel: ADMIN_RESET_2FA=1, deploy, depois hasai.

## Versaun 1.5
OTP email (Brevo). Variável: BREVO_API_KEY, MAIL_FROM (email remetente verifikadu iha Brevo). Ativa iha Profile.

## Versaun 1.6
Pájina Setting: lian, tema, 2FA, OTP email, password, sai.

## Versaun 1.7
Admin aumenta saldu teste ba nia konta no fahe ba uzuáriu (sandbox).

## Versaun 1.8
- **Taxa 0,11%** iha haruka osan, selu link, no faan iha merkadu (foti husi faan-na'in nia osan, refund la lakon taxa). Admin la selu taxa.
- **Komisaun konvite**: ema ne'ebé konvida (link `/?ref=KODIGU`) hetan 0,01% husi tranzasaun ema ne'ebé nia konvida; admin hetan 0,10%. Sein konvite, admin hetan 0,11%. Ho montante ki'ik, taxa arredonda ba sentavu (USD 100 = taxa 11 sentavu: 1 ba ema konvida, 10 ba admin).
- **Troka osan**: USD, EUR, GBP, AUD, IDR, SGD, MYR, PHP, CNY, JPY, BRL. Taxa loos husi frankfurter.dev (backup open.er-api.com); troka taxa la iha → troka la funsiona (la hamosu taxa). Env opsionál `FX_URL`. Taxa 0,11% mós iha troka. Osan troka la konta ba limite loron-loron (USD 500, konta iha USD).
- **Analiza** (loron 30): grafiku tama/sai, taxa selu, komisaun, troka.
- Tabela foun: `invites`, `referrals`, `fees` (kria automátiku).

## Versaun 1.9
- **Investimentu (prátika)**: crypto (BTC, ETH, SOL, XRP, DOGE) no saham (AAPL, MSFT, GOOGL, AMZN, TSLA, NVDA, SPY) ho osan teste. Folin loos: crypto husi CoinGecko, saham husi Stooq (bele tarde; hatudu data). Folin la disponivel = sosa/faan la bele (la hamosu folin). Taxa 0,11% mós iha ne'e. Sosa presiza KYC no konta ba limite loron-loron. **La'ós investimentu loos**: negosiu loos presiza lisensa no parseiru.
- Env opsionál: `CRYPTO_URL`, `STOCK_URL` (uza `{s}` ba kódigu).
- File foun: `invest.py`; tabela foun: `trades`.
- Chat foun: avatar, balaun mensajen ho oras, scroll automátiku. Video call: ekran tomak, kamera ki'ik iha sorin, botaun round (mik, hapara, kamera) ho naran ema.

## Versaun 2.0
- Admin bele sosa/faan crypto no saham ho nia saldu rasik (la presiza KYC, la iha limite loron-loron, la selu taxa).
- **Volume loos** iha pájina 📈: total sosa/faan (USD) ba kada ativu, 🔥 sosa barak liu, 🔻 faan barak liu; periódu 24 oras/7/30 loron/hotu. Dadus husi tabela `trades` (anónimu, ema hotu haree).

## Versaun 2.1
- Merkadu crypto estilu exchange: top 100 koin husi CoinGecko (folin, % 24 oras, volume, kapitál, mini-grafiku), buka naran, ordena (kapitál / sa'e-tun / volume), tab Saham (14 ativu).
- Detalle koin: folin, aas/kraik 24 oras, grafiku candlestick (1/7/30/90 loron), order book (Binance public data, hatudu de'it), sosa ho osan teste.
- Faan 25% / 50% / 100% husi portfolio.
- Env opsionál: `OHLC_URL` (`{id}`,`{days}`), `HIST_URL` (`{s}`), `BOOK_URL` (`{pair}`), `CRYPTO_URL`, `STOCK_URL`.
- Hotu ne'e **dadus no prátika ho osan teste**; la'ós exchange loos.

## Versaun 2.2
- Desain merkadu estilu exchange: lista koin (avatar, par /USDT, volume, folin, pill % 24 oras mean/verde), tab Beli/Jual, Market Order, botaun 25/50/75/100%, disponivel, estimasaun, order book ho bar kedalaman, folin tengah (update kada segundu 4), rasio bids/asks, grafiku candlestick.
- Dadus crypto husi **Binance public market data** (`data-api.binance.vision`: ticker 24h, klines, depth); CoinGecko hatama naran, kapitál, mini-grafiku; se Binance la disponivel, uza CoinGecko de'it. Folin sosa/faan = folin live Binance (USDT ≈ USD, prátika).
- Env opsionál: `BINANCE_URL`, `TICKER_URL` (`{pair}`), `KLINE_URL` (`{pair}`,`{iv}`,`{lim}`), `BOOK_URL`.
- Ida ne'e **hare mercado loos de'it**; sosa/faan ho osan teste. La haruka order ba Binance.

## Versaun 2.3
- Iha tela koin: **Pasar real: osan tama vs osan sai** (1/4/24 oras). Sosa = taker buy, faan = taker sell husi klines Binance (public). Hatudu USD sosa, USD faan, net, %, bar kada oras no sinál (sosa>55% / faan>55% / balansu). Indikadór de'it, la'ós previzaun. Env opsionál: `FLOW_URL` (`{pair}`).

## Versaun 2.4
- Tabela **osan tama / osan sai** ba 1 segundu, 1, 5, 10, 15 minutu, 1, 4, 24 oras, no kolon **prense rasik** (minutu ka oras, 1 minutu to'o loron 7). Klik liña ida atu haree bar, grafiku no sinál. Update kada segundu 4. Fonte: klines Binance (taker buy/sell). Env opsionál: `KLINES_URL` (`{pair}`,`{iv}`,`{lim}`).

## Versaun 2.5 — Spot, Futures, Earn
- Tab Spot / Futures / Earn iha 📈. Hotu uza osan teste (sandbox), la'ós investimentu loos.
- Futures (`derivs.py`): simulasaun perpetual ba folin spot live Binance; leverage 2/5/10/20x, Long/Short, taxa 0,11% husi valor total bainhira loke; liquidasaun bainhira lakon 90% margin (kontrola ho klines); la iha funding.
- Earn: osan USD teste simpan; APY husi DeFiLlama (stablecoin lending Aave/Compound/Spark), fixa bainhira simpan; la'ós produtu Binance. Env `EARN_URL`, `KLINES_URL`.
- Fix: HTML div la taka iha pájina invest.

## Versaun 2.6 — Futures hanesan Binance
- Futures foun: tab Loke/Taka, Isolated + leverage, tipu order Limit / Market / Stop Limit / Stop Market, BBO, slider, Maks loke, Kustu, TP/SL, tab Posisaun / Order loke / Istória, Taka hotu.
- Order Limit/Stop reserva margin; fill bainhira folin to'o (kontrola bainhira loke app, uza klines ba tempu ne'ebé ita la iha). TP/SL kontrola hanesan: liquidasaun → SL → TP.
- Tabela foun: `forders`, `ptp`. La iha funding, la iha Cross margin.

## Versaun 2.7 — Cyber security
- `security.py` (foun): header CSP, HSTS (bainhira `TP_SECURE=1`), Referrer-Policy, Permissions-Policy, COOP/CORP; limite pedidu per IP (login/registu 12/min, API 300/min); verifika Origin ba POST; password fraku/komun/inklui email-naran la bele; login ba email la existe uza tempu hanesan (la hatudu email ida mak iha); sesaun maksimu 5 ba kada konta; erru server la hatudu detallu (500 generiku).
- Pájina Settings: "Seguransa konta" — estadu 2FA, sesaun ativu, istória login (IP + dispozitivu), tombol "Sai husi dispozitivu hotu".
- Render: hatama `TP_SECURE=1` (cookie Secure + HSTS). Admin tenke ativa 2FA.

## Versaun 2.8 — Defeza ativu
- IP klien loos: `CF-Connecting-IP`, ka husi `X-Forwarded-For` hahú husi sorin loos, foti IP públiku uluk (parte sorin karuk la fiar). Uza ba istória login, limite pedidu no ban.
- Armadilha ataka: path hanesan `/.env`, `/wp-login.php`, `/phpmyadmin`, `/.git`… → ban IP 24 oras + log. Login failu 10x iha 10 minutu (konta oin-oin) → ban 1 oras. IP privadu/proxy la bele ban.
- Botaun emerjénsia "Konjela konta": osan la bele sai (transfer, sosa, trade) no sesaun hotu taka; hasai ho password.
- Admin: kartaun "Defeza" (lista ban + tentativa ataka, tombol Hasai ban).
- Defeza de'it: la halo kontra-ataka ba ema seluk.

## Versaun 2.9 — Verifikasaun identidade (dokumentu + tes oin)
- Utilizadór prense KYC, depois haruka: tipu dokumentu (**BI, Pasaporte, Kartaun Eleitoral**), númeru, foto dokumentu (oin/kotuk) no **tes oin**: kámera live, foto 2x (haree kámera + hakat ho gestu ne'ebé server hili: ulun ba karuk/loos/leten/hamnasa). Gestu ho nonce validu 10 minutu.
- Admin haree foto iha fila KYC no aprova/rejeita. **Aprova profile la bele tuir la iha ID + tes oin** (`id_check_missing`).
- Revizaun ho matan, la'ós match automátiku. Duplikadu (dokumentu hanesan uza husi ema seluk) marka ⚠️.
- Foto enkriptadu iha database (Fernet). **Render: tenke hatama `KYC_SECRET`** (liafuan random naruk 40+ karakter, la fahe, la muda — se muda foto sei lakon). Se la iha, fitur taka (fail closed). Admin haree foto = log audit.
- `cryptography` aumenta iha requirements.txt.

## Versaun 3.0 — Alerta 24 oras
- Tabela `alerts` + kartaun "Alerta seguransa" iha Admin (kontajen 24 oras, lista, marka hare ona). Alerta tama bainhira: IP ban, ataka ba konta admin (critical), admin login husi IP foun, user konjela konta, konteúdu perigu blokeia, kontabilidade la balansu (critical), onda login failu (30 iha 5 min).
- Email ba admin (Brevo, `BREVO_API_KEY` + `MAIL_FROM`): maksimu 1 kada tipu iha 10 minutu, 20/oras.
- Filtru: chat, nota transfer, pedidu pagamentu, tiket, anunsiu → blokeia link `javascript:`/`.apk`/`.exe`, script, no husu OTP/password/seed; avizu admin ba link badak (bit.ly) no IP. Foto: JPEG loos de'it, la iha script/PHP hatama.
- Watchdog (thread) kada minutu; `/health` ba uptime monitor (UptimeRobot) atu server la dolar.
- Ida-ne'e la'ós antivirus loos.

## Versaun 3.1 — Email liuhosi Resend ka Brevo
- `mailer.py`: uza `RESEND_API_KEY` (la presiza telemovel/domíniu; husi `onboarding@resend.dev`, **haruka ba email dono konta Resend de'it**) ka Brevo (`BREVO_API_KEY` + `MAIL_FROM`). Resend uluk se rua iha.
- Ba alerta admin (email admin = email Resend) funsiona. Email OTP ba utilizadór seluk presiza domíniu verifikadu iha Resend ka Brevo.

## Versaun 3.2 — Server la dolar
- Thread `keepalive`: kada 10 minutu server hamutuk pedidu ba ninia `RENDER_EXTERNAL_URL/health` (Render hatama rasik). Ida-ne'e halo Render libre la dolar bainhira ema la uza. Taka ho `KEEP_ALIVE=0`.
- Hatama mós UptimeRobot (monitor HTTP kada 5 min ba `/health`) atu hasai server fali bainhira Render halo restart no haruka email se monu.
- Render libre: 750 oras/fulan (sufisiente ba servisu ida 24/7). Restart ba deploy/mantensaun la bele evita.

## Versaun 3.3 — Crypto Timor (simulasaun)
- Tab "🇹🇱 Crypto Timor" iha 📈: koin 10 (`timorcoins.py`), simbulu `TL-XXXX`. Admin bele troka naran, folin inisiál, drift (%/loron, maks ±5) no volatilidade (%/loron) iha Admin → "Crypto Timor". Troka folin/drift/vol = istória foun; naran de'it la muda istória.
- Folin = **SIMULASAUN** (random walk deterministik, minutu-minutu, la sai husi 1/400 to'o 400x folin inisiál). Hotu markadu "SIM"; parámetru (drift, vol) públiku ba utilizadór hotu.
- Volume = osan loos ne'ebé utilizadór trade iha app (la iha volume bot/falsu). Spot de'it (futures la bele).
- Osan teste de'it. Se iha loron ida uza osan loos, folin kontrola husi operadór = manipulasaun merkadu (ilegál) — la halo ida-ne'e.

## Versaun 3.4: Bot SIM
- Admin (Crypto Timor → "Bot SIM 0-400") hili bot hira. Bot = atividade simulasaun ho etiketa 🤖 Bot SIM; **la'ós ema, la iha osan, la toka ledger, la muda folin**.
- Kontador ketak: Trader loos (hotu + 24 oras), Bot SIM, Volume loos, Volume bot. Bot la konta nu'udar trader loos nia volume.

## Versaun 3.5: Crypto Lokál (Spot no Futures ho order avansadu)
- Tab "Crypto Timor" troka naran ba **Crypto Lokál**. Koin lokál agora iha **Spot** no **Futures** (osan teste, folin SIM).
- Spot ba koin lokál: Market, Limit, Stop (Stop Loss), Stop Limit, Take Profit, no TP+SL (OCO). Osan (sosa) ka koin (faan) rai iha order too'o fill ka kansela. Order verifika ho istória folin SIM, nune'e folin ne'ebé toka nível bainhira ita la iha mós fill.
- Futures ba koin lokál uza order Limit/Stop/Stop-Limit no TP/SL hanesan Futures seluk. Fichieru foun: `sporders.py`.
- Database PostgreSQL: kolona `qty` (trades, positions) troka ba BIGINT otomátiku, tanba koin ho folin ki'ik (<1 USD) liu limite 32 bit.

## Versaun 3.6: Order book Bot SIM, alamat koin no konverter
- **Order book koin lokál** moris kada segundu: nivel bot ho etiketa 🤖 (númeru bot) no order ema loos ho 👤. Bot la'ós ema, la fill, la muda folin. Se la iha bot no la iha order loos, order book mamuk (la hatama buat ida).
- **Alamat ba koin ida-idak** (`TAIS-XXXX-XXXX-XXXX`): INTERNAL TimorPay, la'ós blockchain. Bele simu/haruka koin ba ema TimorPay seluk ho alamat ba koin hanesan de'it. Deposit/foti husi liur la posivel.
- **Konverte** koin lokál ida ba seluk ho folin SIM; taxa 0,11% (admin la selu); minimu USD 1. Ficheiru foun: `clocal.py`.

## Versaun 3.7: Game (osan teste)
- Halaman **Game** (🎮): tenke troka USD → **koin game** (100 koin = USD 1) molok aposta. Aposta tama iha eskrow ledger (`gm:{id}`) no selu dala ida de'it; rumah la foti buat ida.
- **Lelang Duel**: pot = aposta rua. Jogador lansu alterna; ida ne'ebé lansu aas liu manán pot menus ninia lansu, oponente ne'ebé hamenus simu lansu ne'e. Tempu 45 segundu, la iha lansu = hanesan (fila).
- **Biliar** (2 jogador online): fíziku iha server (`pool.py`, determinístiku), meja 800x400, bola 1-9, tau bola 5 manán. Bola mutin tama = vez muda + bola-iha-liman. Tempu 60 segundu; 3 dala la tiru = hamenus.
- Osan teste de'it, la iha osan loos. Ficheiru foun: `games.py`, `pool.py`.

## Versaun 3.8
- **Karteira** (deposit/haruka/konverte koin lokál) muda ba tab ketak iha Investimentu (Spot | Futures | Earn | 💼 Karteira), la hamutuk ho Spot/Futures.
- Order book Bot SIM: marka kompaktu "🤖 Bot SIM (simulasaun) · 👤 = ema loos" nafatin hatudu ba ema hotu; númeru bot kada nivel admin de'it mak haree; estatístika trader/bot taka (klik atu loke).

## Versaun 3.9 — folin Crypto Lokál muda tuir sosa/faan loos
- Folin = `start · exp(F / depth)`; F = osan net ne'ebé ema loos sosa menus faan (USD). Sosa = folin sae, faan = folin tun. La iha random walk.
- Sosa/faan boot ba folin: folin média pior liu (slippage); sosa USD N depois faan fali = hetan fali N (sein taxa).
- Order limit/stop/TP/OCO ne'ebé hotu mós muda folin. Konverte muda koin rua. Futures la muda folin.
- Bot SIM: overlay ±0,001% maksimu, la soma, la muda folin loos; label Bot SIM nafatin vizivel.
- Admin: depth (likidés USD) kada koin, públiku. Troka depth la halo folin soe; troka folin inisiál = istória foun.
- Limite folin: 1/400 .. 400× folin inisiál (`price_limit`).
- Sandbox osan teste de'it. Se uza ho osan loos, koin ne'ebé operadór kontrola = manipulasaun merkadu, presiza lisensa BCTL.

## Versaun 4.0 — futures koin lokál ketak husi spot + funding
- Koin lokál iha folin futures rasik: long sosa = folin futures sae, short = tun (kurva rasik, depth futures = 2× depth spot). Spot la muda husi futures, no futures hakat tuir spot.
- Diferensa futures–spot limite e^±0,5. Entrada/saída tuir kurva (round trip = 0 sein taxa).
- Funding kada oras 8 (00:00, 08:00, 16:00 UTC) hanesan Binance: rate = 0,01% + clamp(premium − 0,01%, ±0,05%). Rate > 0: long selu short; < 0: short selu long. Ema ne'ebé la iha osan to'o selu de'it saldu ne'ebé iha. Diferensa tuur iha `system:funding`.
- Funding sei halo antes ação futures hotu, nune'e la bele taka posisaun atu halai husi pagamentu.
- UI: iha Futures hatudu rate funding, tempu to'o oin, folin spot.

## Versaun 4.1 — saldo ketak: Spot / Futures / Earn
- Saldo USD tolu: Spot (karteira prinsipál: deposit, transfere, sosa/faan), Futures (`futw:<id>`: margin, taxa, lukru, funding), Earn (`earnw:<id>`).
- Pindah osan entre saldo: `wal_move` (sein taxa, idempotente ho key). Hare saldo: `wal_balances`. UI: kartu iha leten Spot/Futures/Earn.
- Futures la uza saldo Spot ona: tenke pindah uluk. Akaun futures/earn mós bloka se konta frozen.

## Versaun 4.2 — Grid bot, Margin, Total aset
- **Grid bot** (`gridbot.py`): Spot (long) ka Futures (long/short, lev 2-20x). Hili koin, folin ki'ik/boot, 2-50 grid, USD. Bot sosa iha liña tun no faan iha liña sae; lao automátiku (avalia bainhira hare lista), simulasaun iha escrow `grid:<id>`, la muda folin merkadu. Taxa 0,11% husi volume bainhira para. Futures liquida bainhira ekuidade ≤10% investimentu. Maksimu 5 grid aktivu. Koin lokál uza istória folin loos; koin seluk uza folin agora de'it.
- **Margin spot**: saldo Margin (`marw`), alavankajen 2/3/5x, juros 0,03%/loron ba osan empresta, liquida bainhira lakon 90% margin. Sosa koin lokál muda folin spot.
- **Isolated margin futures**: `futures_addmargin` tau margin tan ba posisaun ida, folin liquidasaun muda.
- **Total aset** (`assets_total`): Spot + Futures (saldo, posisaun, order) + Earn + Margin + Grid + koin + koin game.
- Saldo Margin tama iha pindah osan (Spot/Futures/Earn/Margin).

## Versaun 4.3 — Admin tarik fali transfere sala
- `reversal.py`: admin hili transfere entre utilizadór (Admin → kartu "Tarik fali transfere"), hakerek motivu (5-140 letra), osan fila husi resipiente ba sender. Ledger la edita: transasaun foun "Reversal of TP-…" iha istória rua; audit log. Bele dala ida, to'o loron 30; resipiente tenke iha osan (se la'e, erru insufficient_funds). Taxa transfere la fila.

## Versaun 4.4 — App (PWA)
- Instala hanesan app: manifest + service worker (`sw.js`) + ikon PNG (192/512/maskable/apple). Botaun "📲 Instala app" sai iha Chrome Android. iPhone: Safari → Share → Add to Home Screen.
- Service worker la rai dadus konta: de'it kulit pájina no ikon; API hotu ba servidór direta.
- Ba APK/Play Store: uza pwabuilder.com ho URL site (TWA). Presiza domain HTTPS (Render fó).


## Versaun 4.6-4.7
- AI assistente: tenta modelu Gemini oioin automátiku; erru espesifiku (ai_model_missing, ai_key_rejected, ai_quota).
- **AI Control** (admin de'it, pájina Admin): chat ho AI neʼebé uza lista ferramenta fiksa (haree alerta/audit, ban IP, konjela konta, defend_now). Buat boot (reverse_transfer, lockdown, admin_action) presiza admin klik Konfirma. Defeza automátika kada minutu 1 (ban IP neʼebé koko konta barak, konjela konta ataka, lockdown se livru la balansu). Hotu rai iha audit. AI defende app ida-ne'e de'it.

- v4.9: email alerta login husi dispozitivu foun (ba utilizadór); alerta admin bainhira osan sai lais demais (USD 300 iha minutu 10).

## Versaun 5.0 (seguransa)
- Konfirmasaun AI Control husi admin presiza password (no kódigu 2FA se ativu); 5 sala iha minutu 10 = bloku.
- ADMIN_IPS (opsionál, Render Environment): admin uza de'it husi IP sira ne'e. Hasai variável atu loke fali.
- Konta foun: limite USD 50 iha oras 24 dahuluk depois KYC aprova.
- Rate limit per utilizadór (240/min) no ba haruka osan (20/min).

## Versaun 5.1
- Rejista presiza konfirma email: kódigu 6 dígitu haruka ba Gmail, validu minutu 15, sala dala 5 = bloku, haruka fali ida kada minutu 1 (maks. 5/oras). Gmail ho '+' no kópia ho tetesi la bele. Domain permitidu: EMAIL_DOMAINS (default gmail.com; '*' = hotu). Konta tuan la afeta. Presiza RESEND_API_KEY ka BREVO_API_KEY+MAIL_FROM; se laiha, verifikasaun la ativu.

## Versaun 5.2
- Admin kria koin lokál foun ida-ida (tc_create) no hamoos (tc_delete) husi kartaun Crypto Lokál (admin) ka husi chat AI Control. Maksimu 40 koin; koin ne'ebé ema sei iha la bele hamoos.

## Versaun 5.3
- Video & Karaoke: ema post link YouTube ka TikTok (link kompletu), app rai de'it ID, player ofisiál embed (youtube-nocookie / tiktok embed). Kategoria Musik/Karaoke/Seluk, like, report (3 report = subar to'o admin haree), admin hamoos/restaura. Limite 10 video/loron. CSP + Permissions-Policy aumenta ba ami embed.

## Versaun 5.4
- Video: istória 'Ha'u nonton ona' no 'Populár' (rai de'it link no kontadór, la rai video rasik). 
- Sponsor/Promosaun (admin): promove atividade, negósiu ka video iha Uma no pájina Video ho etiketa 'Sponsor', link https, imajen ki'ik, loron 1-90, estatístika haree no klik.

## Versaun 5.5
- Ema bele selu atu halo promosaun rasik (pájina Halo promosaun): 1 loron USD 1, 3 loron USD 2,50, 7 loron USD 5, 1 fulan (30 loron) USD 15 (admin bele muda folin). Osan hein iha eskrow to'o admin aprova; rejeita ka kansela = osan fila (taxa 0,11 0x0p+0 fila). Presiza KYC. Maksimu 3 hein aprovasaun.
