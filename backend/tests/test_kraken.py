"""Kraken sync (services/kraken.py): a key that can only query funds (one that
can withdraw is refused), every balance read before anything is written, one
position per coin priced from Kraken, and a cost the user types once (PRU) that
the sync keeps.

Kraken is played by an httpx MockTransport answering with the documented
response shapes and invented balances; it checks every signature and nonce."""
import base64
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

import services.market_data as md
from models import AccountBalanceSnapshot, Holding
from services import kraken

KEY = "test-kraken-api-key-3141"
SECRET = base64.b64encode(b"test-kraken-private-key-2718-invented").decode()

# Euro per unit, through the routes the fake market offers (see FakeKraken).
BTC_EUR, ETH_EUR = 60_000.0, 2_000.0
TODAY = date.today()
CANDLE_DAYS = [TODAY - timedelta(days=n) for n in (3, 2, 1, 0)]
CANDLE_CLOSES = [50_000.0, 55_000.0, 58_000.0, 60_000.0]


def _candle(day: date, close: float) -> list:
    ts = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
    return [ts, "0", "0", "0", f"{close:.1f}", "0", "0", 0]


def _error(message: str) -> httpx.Response:
    return httpx.Response(200, json={"error": [message], "result": {}})


class FakeKraken:
    """Kraken's API, as far as the sync uses it."""

    def __init__(self):
        self.can_withdraw = False
        self.can_query_funds = True
        self.balance = {
            "XXBT": "0.0500000000",
            "XETH": "0.3000000000", "ETH2.S": "0.2000000000",       # staked ETH: the same coin
            "DOT": "10.0000000000", "DOT.S": "20.0000000000",       # staked DOT added to DOT
            "ZEUR": "250.0000", "ZUSD": "50.0000",
            "SHIB": "1000000.00000", "XYZ": "2.0000000000",
            "SOL": "3.0000000000", "LDO": "100.0000000000",
            "DUST": "0.5000000000", "NOPAIR": "10.0000000000",
            "AAPLX.T": "1.0000000000", "ADA.HOLD": "5.00000000",    # not taken, but named
            "XLTC": "0.0000000000",
        }
        self.assets = {"XXBT": "XBT", "XETH": "ETH", "ETH2": "ETH2", "ZEUR": "EUR", "ZUSD": "USD", "DOT": "DOT",
                       "SHIB": "SHIB", "XYZ": "XYZ", "SOL": "SOL", "LDO": "LDO", "USDT": "USDT", "DUST": "DUST",
                       "NOPAIR": "NOPAIR", "XLTC": "LTC"}
        self.pairs = {
            "XXBTZEUR": ("XXBT", "ZEUR", "online"), "XXBTZEUR.d": ("XXBT", "ZEUR", "online"),
            "XETHZEUR": ("XETH", "ZEUR", "online"), "DOTEUR": ("DOT", "ZEUR", "online"),
            "SHIBEUR": ("SHIB", "ZEUR", "online"), "XYZXBT": ("XYZ", "XXBT", "online"),
            "SOLUSD": ("SOL", "ZUSD", "online"), "ZEURZUSD": ("ZEUR", "ZUSD", "online"),
            "LDOUSDT": ("LDO", "USDT", "online"), "USDTEUR": ("USDT", "ZEUR", "online"),
            "DUSTEUR": ("DUST", "ZEUR", "online"), "NOPAIREUR": ("NOPAIR", "ZEUR", "cancel_only"),
        }
        self.prices = {"XXBTZEUR": BTC_EUR, "XXBTZEUR.d": 1.0, "XETHZEUR": ETH_EUR, "DOTEUR": 5.0,
                       "SHIBEUR": 0.00001, "XYZXBT": 0.0001, "SOLUSD": 165.0, "ZEURZUSD": 1.10,
                       "LDOUSDT": 0.44, "USDTEUR": 0.9, "DUSTEUR": 0.0001, "NOPAIREUR": 3.0}
        self.ohlc = {"XXBTZEUR": [_candle(d, c) for d, c in zip(CANDLE_DAYS, CANDLE_CLOSES)]}
        self.fail: set[str] = set()
        self.last_nonce: dict[str, int] = defaultdict(int)
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        if path in self.fail:
            return httpx.Response(503)
        if path.startswith("/0/private/"):
            body = request.content.decode()
            params = dict(parse_qsl(body))
            if request.headers.get("API-Key") != KEY:
                return _error("EAPI:Invalid key")
            if request.headers.get("API-Sign") != kraken.sign(path, params["nonce"], body, SECRET):
                return _error("EAPI:Invalid signature")
            nonce = int(params["nonce"])
            if nonce <= self.last_nonce[KEY]:
                return _error("EAPI:Invalid nonce")
            self.last_nonce[KEY] = nonce
            if path == "/0/private/WithdrawMethods":
                if not (self.can_withdraw and self.can_query_funds):
                    return _error("EGeneral:Permission denied")
                return httpx.Response(200, json={"error": [], "result": [{"asset": "XXBT", "method": "Bitcoin"}]})
            if path == "/0/private/Balance":
                if not self.can_query_funds:
                    return _error("EGeneral:Permission denied")
                return httpx.Response(200, json={"error": [], "result": self.balance})
            return httpx.Response(404)
        if path == "/0/public/Assets":
            return httpx.Response(200, json={"error": [], "result": {
                k: {"aclass": "currency", "altname": v, "decimals": 10} for k, v in self.assets.items()}})
        if path == "/0/public/AssetPairs":
            return httpx.Response(200, json={"error": [], "result": {
                k: {"altname": k, "base": b, "quote": q, "status": s} for k, (b, q, s) in self.pairs.items()}})
        if path == "/0/public/Ticker":
            asked = request.url.params["pair"].split(",")
            unknown = [p for p in asked if p not in self.prices]
            if unknown:
                return _error("EQuery:Unknown asset pair")
            return httpx.Response(200, json={"error": [], "result": {
                p: {"c": [f"{self.prices[p]:.10f}", "1.0"]} for p in asked}})
        if path == "/0/public/OHLC":
            pair = request.url.params["pair"]
            return httpx.Response(200, json={"error": [], "result": {pair: self.ohlc.get(pair, []), "last": 0}})
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeKraken()
    real = httpx.AsyncClient
    monkeypatch.setattr(kraken, "_client",
                        lambda: real(base_url="https://api.kraken.com", transport=httpx.MockTransport(fake)))
    kraken._assets_cache.clear()
    kraken._pairs_cache.clear()
    kraken._history_cache.clear()
    monkeypatch.setattr(md, "_backoff", md._Backoff())
    return fake


@pytest.fixture
def h(seed_data):
    return {"X-Profile-Id": str(seed_data["profile"].id)}


async def _configure(client: AsyncClient, h: dict, account_id: int):
    for key, value in ((kraken.KEY, KEY), (kraken.SECRET, SECRET), (kraken.ACCOUNT, str(account_id))):
        res = await client.put(f"/api/settings/{key}", headers=h, json={"value": value})
        assert res.status_code == 200


async def _positions(db_session, account_id: int) -> dict[str, Holding]:
    # The API shares this session: re-read the rows as the API left them.
    rows = (await db_session.execute(
        select(Holding).where(Holding.account_id == account_id).execution_options(populate_existing=True)
    )).scalars().all()
    return {r.ticker: r for r in rows}


# ── Requests ────────────────────────────────────────────────────────────────

def test_the_signature_is_krakens_documented_example():
    # Not a real key: the public sample from Kraken's documentation.
    # https://docs.kraken.com/api/docs/guides/spot-rest-auth
    secret = "kQH5HW/8p1uGOVjbgWA7FunAmGO8lsSUXNsu3eow76sz84Q18fWxnyRzBHCd3pd5nE9qa99HAZtuZuj6F1huXg=="
    nonce = "1616492376594"
    body = f"nonce={nonce}&ordertype=limit&pair=XBTUSD&price=37500&type=buy&volume=1.25"
    assert kraken.sign("/0/private/AddOrder", nonce, body, secret) == \
        "4/dpxb3iT4tp/ZCVEwSnEsLxx0bqyhLpdfOpc6fn7OR8+UClSV5n9E6aSS8MPtnRfp32bAb0nmbRn6H8ndwLUQ=="


async def test_nonces_keep_increasing_even_within_one_millisecond(fake):
    async with kraken._client() as client:
        call = kraken.Private(client, KEY, SECRET)
        for _ in range(5):
            await call("Balance")
    assert fake.calls.count("/0/private/Balance") == 5


def test_asset_codes_become_coins():
    names = {"XXBT": "XBT", "XETH": "ETH", "ZEUR": "EUR", "XXDG": "XDG"}
    assert kraken.canonical("XXBT", names) == "BTC"
    assert kraken.canonical("XBT.M", names) == "BTC"
    assert kraken.canonical("ETH2.S", names) == "ETH"
    assert kraken.canonical("DOT.S", names) == "DOT"
    assert kraken.canonical("USDT.F", names) == "USDT"
    assert kraken.canonical("SOL.B", names) == "SOL"
    assert kraken.canonical("XXDG", names) == "DOGE"
    assert kraken.canonical("ZEUR", names) == "EUR"
    assert kraken.canonical("AAPLX.T", names) is None       # a tokenized stock
    assert kraken.canonical("ADA.HOLD", names) is None      # a suffix not known here


# ── Read-only, as far as Kraken lets it be checked ──────────────────────────

async def test_a_key_that_can_withdraw_is_refused_before_anything_is_read(
        client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    fake.can_withdraw = True

    tested = await client.post("/api/investments/kraken/test", headers=h)
    assert tested.status_code == 400
    assert "retirer des fonds" in tested.json()["detail"] and "Query Funds" in tested.json()["detail"]

    synced = await client.post("/api/investments/kraken/sync", headers=h)
    assert synced.status_code == 400
    assert "/0/private/Balance" not in fake.calls
    assert await _positions(db_session, acc.id) == {}
    status = (await client.get("/api/investments/kraken/status", headers=h)).json()
    assert status["last_status"].startswith("erreur: Cette clé peut aussi retirer")

    fake.can_withdraw = False
    fake.can_query_funds = False
    res = await client.post("/api/investments/kraken/test", headers=h)
    assert res.status_code == 400 and "cochez « Query Funds »" in res.json()["detail"]
    fake.can_query_funds = True
    assert (await client.post("/api/investments/kraken/test", headers=h)).json() == {"read_only": True}


async def test_a_probe_that_fails_is_never_taken_for_read_only(client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    fake.fail = {"/0/private/WithdrawMethods"}
    res = await client.post("/api/investments/kraken/sync", headers=h)
    assert res.status_code == 502
    assert "/0/private/Balance" not in fake.calls
    assert await _positions(db_session, acc.id) == {}


async def test_status_needs_the_key_the_secret_and_an_investment_account(
        client: AsyncClient, seed_data, h, fake, extra_profile):
    status = (await client.get("/api/investments/kraken/status", headers=h)).json()
    assert status["configured"] is False and status["account_id"] is None

    # A current account never receives positions.
    await _configure(client, h, seed_data["account_courant"].id)
    assert (await client.get("/api/investments/kraken/status", headers=h)).json()["configured"] is True
    res = await client.post("/api/investments/kraken/sync-preview", headers=h)
    assert res.status_code == 400 and "compte d'investissement" in res.json()["detail"]

    # Another profile's account neither.
    other = {"X-Profile-Id": str(extra_profile.id)}
    await _configure(client, other, seed_data["account_inv"].id)
    res = await client.post("/api/investments/kraken/sync-preview", headers=other)
    assert res.status_code == 400 and "compte d'investissement" in res.json()["detail"]


# ── Reading the balances ────────────────────────────────────────────────────

async def test_the_preview_reads_every_balance_and_writes_nothing(
        client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)

    res = await client.post("/api/investments/kraken/sync-preview", headers=h)
    assert res.status_code == 200, res.text
    preview = res.json()
    lines = {ln["asset"]: ln for ln in preview["lines"]}

    assert set(lines) == {"BTC", "ETH", "DOT", "EUR", "USD", "SHIB", "XYZ", "SOL", "LDO"}
    assert {a: ln["status"] for a, ln in lines.items()} == dict.fromkeys(lines, "new")
    assert lines["BTC"]["value_cents"] == 300_000 and lines["BTC"]["name"] == "Bitcoin"
    assert lines["ETH"]["quantity"] == pytest.approx(0.5)               # 0,3 + 0,2 staked
    assert lines["ETH"]["value_cents"] == 100_000
    assert lines["DOT"]["quantity"] == 30 and lines["DOT"]["value_cents"] == 15_000
    assert lines["SOL"]["value_cents"] == 45_000                        # via the dollar
    assert lines["LDO"]["value_cents"] == 3_960                         # via USDT
    assert lines["XYZ"]["value_cents"] == 1_200 and lines["XYZ"]["name"] == "XYZ"   # via bitcoin
    assert lines["EUR"] == {**lines["EUR"], "is_cash": True, "value_cents": 25_000, "name": "Liquidités"}
    assert lines["USD"] == {**lines["USD"], "is_cash": True, "value_cents": 4_545}  # 50 / EURUSD 1,10
    # A coin worth less than a cent keeps its price: 1 000 000 × 0,00001 € = 10 €.
    assert lines["SHIB"]["value_cents"] == 1_000
    assert lines["SHIB"]["price_cents"] == pytest.approx(0.001)
    assert preview["small_count"] == 1                                  # DUST
    assert preview["unpriced"] == ["NOPAIR"]                            # its only pair is not online
    assert preview["unread"] == ["AAPLX.T", "ADA.HOLD"]
    assert preview["total_cents"] == sum(ln["value_cents"] for ln in preview["lines"])

    assert await _positions(db_session, acc.id) == {}


async def test_a_balance_that_cannot_be_read_writes_nothing(client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    assert (await client.post("/api/investments/kraken/sync", headers=h)).status_code == 200
    before = {t: p.quantity for t, p in (await _positions(db_session, acc.id)).items()}

    fake.fail = {"/0/private/Balance"}
    res = await client.post("/api/investments/kraken/sync", headers=h)
    assert res.status_code == 502 and res.json()["detail"] == "Kraken a répondu 503."
    assert {t: p.quantity for t, p in (await _positions(db_session, acc.id)).items()} == before
    status = (await client.get("/api/investments/kraken/status", headers=h)).json()
    assert status["last_status"] == "erreur: Kraken a répondu 503."


async def test_kraken_errors_get_french_messages(client: AsyncClient, seed_data, h, fake, monkeypatch):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    for error, status, words in (("EAPI:Rate limit exceeded", 429, "limite les requêtes"),
                                 ("EGeneral:Temporary lockout", 429, "limite les requêtes"),
                                 ("EService:Unavailable", 502, "indisponible"),
                                 ("EAPI:Invalid nonce", 400, "autre programme")):
        monkeypatch.setattr(kraken, "_client", lambda e=error, real=httpx.AsyncClient: real(
            base_url="https://api.kraken.com", transport=httpx.MockTransport(lambda r: _error(e))))
        res = await client.post("/api/investments/kraken/test", headers=h)
        assert res.status_code == status and words in res.json()["detail"], (error, res.text)


# ── Positions ───────────────────────────────────────────────────────────────

async def test_a_sync_creates_positions_whose_cost_is_unknown(client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)

    res = await client.post("/api/investments/kraken/sync", headers=h)
    assert res.status_code == 200, res.text
    assert (res.json()["created"], res.json()["updated"], res.json()["removed"]) == (9, 0, 0)

    positions = await _positions(db_session, acc.id)
    assert set(positions) == {"BTC", "ETH", "DOT", "CASH.EUR", "CASH.USD", "SHIB", "XYZ", "SOL", "LDO"}
    btc = positions["BTC"]
    assert (btc.sync_source, btc.asset_type, btc.currency, btc.cost_basis_cents) == ("kraken", "crypto", "EUR", None)
    assert positions["CASH.EUR"].cost_basis_cents == 25_000            # cash: worth what it is
    assert positions["CASH.USD"].currency == "USD"

    account = next(a for a in (await client.get("/api/investments/accounts", headers=h)).json() if a["id"] == acc.id)
    by_ticker = {x["ticker"]: x for x in account["holdings"]}
    # The interface needs to know: the code is read-only, the chart asks Kraken.
    assert by_ticker["BTC"]["sync_source"] == "kraken"
    assert by_ticker["BTC"]["current_value_cents"] == 300_000 and by_ticker["BTC"]["price_status"] == "ok"
    assert by_ticker["BTC"]["gain_cents"] is None and by_ticker["BTC"]["gain_pct"] is None
    assert by_ticker["SHIB"]["current_value_cents"] == 1_000
    status = (await client.get("/api/investments/kraken/status", headers=h)).json()
    assert status["last_status"] == "ok: 9 nouvelle(s), 0 mise(s) à jour"


async def test_the_pru_is_kept_as_quantities_change_and_a_coin_that_left_is_removed(
        client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    await client.post("/api/investments/kraken/sync", headers=h)
    positions = await _positions(db_session, acc.id)
    # The user types a PRU: 48 000 € for BTC (0,05 → 2 400 €), 1 500 € for ETH (0,5 → 750 €).
    for ticker, cost in (("BTC", 240_000), ("ETH", 75_000)):
        assert (await client.put(f"/api/investments/holdings/{positions[ticker].id}", headers=h,
                                 json={"cost_basis_cents": cost})).status_code == 200

    # A fifth of the BTC sold, more ETH staked, the SOL gone.
    fake.balance["XXBT"] = "0.04"
    fake.balance["ETH2.S"] = "0.3"
    del fake.balance["SOL"]
    preview = (await client.post("/api/investments/kraken/sync-preview", headers=h)).json()
    lines = {ln["asset"]: ln for ln in preview["lines"]}
    assert (lines["BTC"]["status"], lines["BTC"]["previous_quantity"], lines["BTC"]["review_cost"]) == ("updated", 0.05, False)
    assert (lines["ETH"]["status"], lines["ETH"]["review_cost"]) == ("updated", True)   # bought: PRU to review
    assert (lines["SOL"]["status"], lines["SOL"]["quantity"], lines["SOL"]["value_cents"]) == ("removed", 0, 45_000)
    assert lines["LDO"]["status"] == "unchanged"

    res = (await client.post("/api/investments/kraken/sync", headers=h)).json()
    assert (res["created"], res["updated"], res["removed"]) == (0, 2, 1)
    positions = await _positions(db_session, acc.id)
    assert "SOL" not in positions
    assert (positions["BTC"].quantity, positions["BTC"].cost_basis_cents) == (0.04, 192_000)    # PRU 48 000 €
    assert positions["ETH"].quantity == pytest.approx(0.6) and positions["ETH"].cost_basis_cents == 90_000


async def test_a_hand_made_line_with_the_same_code_is_adopted(client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    pid = seed_data["profile"].id
    db_session.add_all([
        Holding(profile_id=pid, account_id=acc.id, ticker="BTC", name="Mon bitcoin", quantity=0.05,
                cost_basis_cents=100_000, currency="EUR", asset_type="crypto"),
        Holding(profile_id=pid, account_id=acc.id, ticker="SOL", name="Solana", quantity=3,
                cost_basis_cents=30_000, currency="USD", asset_type="crypto"),
        Holding(profile_id=pid, account_id=acc.id, ticker="CW8.PA", name="MSCI World", quantity=2,
                cost_basis_cents=90_000, currency="EUR", asset_type="etf"),
    ])
    await db_session.commit()
    await _configure(client, h, acc.id)

    res = await client.post("/api/investments/kraken/sync", headers=h)
    assert res.status_code == 200, res.text
    positions = await _positions(db_session, acc.id)
    btc, sol = positions["BTC"], positions["SOL"]
    assert (btc.sync_source, btc.name, btc.cost_basis_cents) == ("kraken", "Mon bitcoin", 100_000)
    # Its cost was in dollars: not converted on a guess.
    assert (sol.sync_source, sol.currency, sol.cost_basis_cents) == ("kraken", "EUR", None)
    # A line Kraken knows nothing about is not Kraken's to remove.
    assert positions["CW8.PA"].sync_source is None

    fake.balance = {}
    await client.post("/api/investments/kraken/sync", headers=h)
    assert set(await _positions(db_session, acc.id)) == {"CW8.PA"}


async def test_positions_handed_over_from_binance_keep_their_pru_or_go(
        client: AsyncClient, seed_data, h, fake, db_session):
    """Migration 023 turned the old Binance lines into Kraken ones: the first
    sync keeps the PRU of the coins still held and removes the others."""
    acc = seed_data["account_inv"]
    pid = seed_data["profile"].id
    db_session.add_all([
        Holding(profile_id=pid, account_id=acc.id, ticker="BTC", name="Bitcoin", quantity=0.1,
                cost_basis_cents=400_000, currency="EUR", asset_type="crypto", sync_source="kraken"),
        Holding(profile_id=pid, account_id=acc.id, ticker="BNB", name="BNB", quantity=2,
                cost_basis_cents=None, currency="EUR", asset_type="crypto", sync_source="kraken"),
    ])
    await db_session.commit()
    await _configure(client, h, acc.id)
    preview = (await client.post("/api/investments/kraken/sync-preview", headers=h)).json()
    lines = {ln["asset"]: ln for ln in preview["lines"]}
    assert lines["BNB"]["status"] == "removed" and lines["BNB"]["value_cents"] is None   # no BNB pair here
    await client.post("/api/investments/kraken/sync", headers=h)
    positions = await _positions(db_session, acc.id)
    assert "BNB" not in positions
    assert (positions["BTC"].quantity, positions["BTC"].cost_basis_cents) == (0.05, 200_000)


async def test_a_kraken_code_is_not_edited(client: AsyncClient, seed_data, h, fake, db_session):
    acc = seed_data["account_inv"]
    await _configure(client, h, acc.id)
    await client.post("/api/investments/kraken/sync", headers=h)
    btc = (await _positions(db_session, acc.id))["BTC"]
    res = await client.put(f"/api/investments/holdings/{btc.id}", headers=h, json={"ticker": "bitcoin"})
    assert res.status_code == 400
    assert (await client.put(f"/api/investments/holdings/{btc.id}", headers=h,
                             json={"ticker": "BTC", "name": "Bitcoin (Ledger)"})).status_code == 200


# ── Prices and history ──────────────────────────────────────────────────────

def test_the_route_to_a_euro_price():
    pairs = {("BTC", "EUR"): "XXBTZEUR", ("EUR", "USD"): "ZEURZUSD", ("SOL", "USD"): "SOLUSD",
             ("XYZ", "BTC"): "XYZXBT", ("LDO", "USDT"): "LDOUSDT", ("USDT", "EUR"): "USDTEUR"}
    assert kraken.eur_route("BTC", pairs) == [("XXBTZEUR", 1)]
    assert kraken.eur_route("USD", pairs) == [("ZEURZUSD", -1)]
    assert kraken.eur_route("SOL", pairs) == [("SOLUSD", 1), ("ZEURZUSD", -1)]
    assert kraken.eur_route("LDO", pairs) == [("LDOUSDT", 1), ("USDTEUR", 1)]
    assert kraken.eur_route("XYZ", pairs) == [("XYZXBT", 1), ("XXBTZEUR", 1)]
    assert kraken.eur_route("NOPE", pairs) is None
    assert kraken.eur_route("EUR", pairs) == []


async def test_kraken_btc_and_yahoo_btc_keep_their_own_prices(db_session, seed_data, fake, monkeypatch):
    """Yahoo's "BTC" is a NYSE-listed ETF: it must never borrow bitcoin's price."""
    from routers.investments import enrich_holdings_batch

    pid, acc = seed_data["profile"].id, seed_data["account_inv"]
    coin = Holding(profile_id=pid, account_id=acc.id, ticker="BTC", name="Bitcoin", quantity=0.05,
                   cost_basis_cents=None, currency="EUR", asset_type="crypto", sync_source="kraken")
    etf = Holding(profile_id=pid, account_id=seed_data["account_courant"].id, ticker="BTC",
                  name="Grayscale Bitcoin Mini Trust", quantity=10, cost_basis_cents=40_000,
                  currency="USD", asset_type="etf")
    db_session.add_all([coin, etf])
    await db_session.commit()

    async def yahoo(tickers):
        return {"BTC": (45.0, "USD")} if "BTC" in tickers else {}

    monkeypatch.setattr(md, "_fetch_stock_prices", yahoo)
    monkeypatch.setattr(md, "_fetch_dividend_details", lambda tickers: _none())
    await md.refresh_all_prices(db_session, force=True)

    rows = dict((await db_session.execute(text("SELECT ticker, price_cents FROM price_cache"))).all())
    assert rows == {"BTC": 4_500, "KRAKEN:BTC": BTC_EUR * 100}
    coin_out, = await enrich_holdings_batch(db_session, [coin], "EUR")
    etf_out, = await enrich_holdings_batch(db_session, [etf], "USD")
    assert coin_out["current_value_cents"] == 300_000
    assert etf_out["current_value_cents"] == 45_000


async def _none():
    return {}


async def test_history_comes_from_kraken_candles(client: AsyncClient, db_session, seed_data, h, fake, monkeypatch):
    import routers.investments as inv

    pid, acc = seed_data["profile"].id, seed_data["account_inv"]
    db_session.add(Holding(profile_id=pid, account_id=acc.id, ticker="BTC", name="Bitcoin", quantity=0.1,
                           cost_basis_cents=None, currency="EUR", asset_type="crypto", sync_source="kraken"))
    await db_session.commit()

    async def yahoo(ticker, period="1y"):
        raise AssertionError(f"Yahoo asked for {ticker}")

    monkeypatch.setattr(md, "fetch_historical_prices", yahoo)
    series = await inv._holdings_monthly_values(db_session, acc.id, "EUR")
    last_close: dict[str, float] = {}
    for d, c in zip(CANDLE_DAYS, CANDLE_CLOSES):
        last_close[d.strftime("%Y-%m")] = c
    assert {s["month"]: s["amount_cents"] for s in series} == {m: round(c * 0.1 * 100) for m, c in last_close.items()}

    res = (await client.get("/api/investments/history/BTC?period=1mo&source=kraken", headers=h)).json()
    assert [p["close"] for p in res["data"]] == CANDLE_CLOSES


async def test_bitcoin_and_ethereum_are_references_from_kraken(client: AsyncClient, h, fake, monkeypatch):
    """A crypto account is compared with Bitcoin and Ethereum, not stock
    indices — and those references come from Kraken, never from Yahoo."""
    listed = {b["key"]: b["kind"] for b in (await client.get("/api/investments/benchmarks", headers=h)).json()}
    assert listed["btc"] == listed["eth"] == "crypto" and listed["sp500"] == "index"

    async def yahoo(ticker, period="1y"):
        raise AssertionError(f"Yahoo asked for {ticker}")

    monkeypatch.setattr(md, "fetch_historical_prices", yahoo)
    res = (await client.get("/api/investments/benchmark/btc?period=1mo", headers=h)).json()
    assert res["name"] == "Bitcoin"
    assert [p["pct"] for p in res["data"]] == [0, 10.0, 16.0, 20.0]     # 50 000 → 55 000 → 58 000 → 60 000


# ── Secrets ─────────────────────────────────────────────────────────────────

async def test_the_key_and_the_secret_never_leave(client: AsyncClient, seed_data, h, fake, caplog):
    acc = seed_data["account_inv"]
    for key, value in ((kraken.KEY, KEY), (kraken.SECRET, SECRET)):
        echoed = await client.put(f"/api/settings/{key}", headers=h, json={"value": value})
        assert echoed.json() == {"key": key, "value": None}
        assert (await client.get(f"/api/settings/{key}", headers=h)).json() == {"key": key, "value": None}
    await client.put(f"/api/settings/{kraken.ACCOUNT}", headers=h, json={"value": str(acc.id)})
    everything = str((await client.get("/api/settings", headers=h)).json())
    status = str((await client.get("/api/investments/kraken/status", headers=h)).json())
    assert KEY not in everything + status and SECRET not in everything + status

    # A wrong secret: Kraken refuses the signature; the answer names neither.
    wrong = base64.b64encode(b"not-the-private-key").decode()
    await client.put(f"/api/settings/{kraken.SECRET}", headers=h, json={"value": wrong})
    caplog.set_level(logging.DEBUG)          # after the writes: the SQL driver logs what it stores
    res = await client.post("/api/investments/kraken/sync", headers=h)
    assert res.status_code == 400 and res.json()["detail"] == "Kraken refuse la signature : vérifiez la clé privée."
    stored = str((await client.get("/api/investments/kraken/status", headers=h)).json())
    for secret in (KEY, SECRET, wrong):
        assert secret not in res.text + stored + caplog.text

    # A secret that is not even base64: said so, before anything is sent.
    await client.put(f"/api/settings/{kraken.SECRET}", headers=h, json={"value": "pas une clé!"})
    res = await client.post("/api/investments/kraken/test", headers=h)
    assert res.status_code == 400 and "clé privée Kraken n'est pas valide" in res.json()["detail"]


async def test_network_errors_do_not_quote_the_request(fake):
    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url} with {request.headers}")

    real = httpx.AsyncClient
    async with real(base_url="https://api.kraken.com", transport=httpx.MockTransport(boom)) as client:
        with pytest.raises(kraken.KrakenError) as caught:
            await kraken.Private(client, KEY, SECRET)("Balance")
    assert str(caught.value) == "Kraken ne répond pas : réessayez plus tard."
    assert caught.value.__suppress_context__


def test_diagnostics_mask_a_signature_in_a_url():
    from services.ibkr_flex import redact_secrets

    line = "GET https://example.invalid/api?recvWindow=10000&timestamp=1&signature=9f86d081884c7d65"
    assert redact_secrets(line).endswith("&signature=•••")


# ── Unknown cost, and accounts valued by their positions ────────────────────

async def test_a_position_typed_without_a_cost_has_no_gain(client: AsyncClient, seed_data, h, db_session):
    acc = seed_data["account_inv"]
    res = await client.post(f"/api/investments/accounts/{acc.id}/holdings", headers=h, json={
        "ticker": "AI.PA", "name": "Air Liquide", "quantity": 2, "currency": "EUR", "asset_type": "stock"})
    assert res.status_code == 200, res.text
    hid = res.json()["id"]
    await db_session.execute(text(
        "INSERT INTO price_cache (ticker, price_cents, currency, fetched_at, source) VALUES ('AI.PA', 18000, 'EUR', :t, 'live')"
    ), {"t": datetime.utcnow()})
    await db_session.commit()
    account = next(a for a in (await client.get("/api/investments/accounts", headers=h)).json() if a["id"] == acc.id)
    holding = account["holdings"][0]
    assert (holding["id"], holding["cost_basis_cents"], holding["current_value_cents"]) == (hid, None, 36_000)
    assert (holding["gain_cents"], account["holdings_gain_cents"], account["holdings_gain_pct"]) == (None, None, None)
    assert account["holdings_without_cost"] == 1


async def test_an_account_with_positions_follows_them_not_an_older_statement(
        client: AsyncClient, seed_data, h, db_session, monkeypatch):
    """Before its first sync, a crypto account is followed by statements. Once
    it holds positions, its line in the evolution chart follows them, like its
    value and the dashboard already did."""
    acc, pid = seed_data["account_inv"], seed_data["profile"].id
    db_session.add_all([
        AccountBalanceSnapshot(account_id=acc.id, date=date(2026, 5, 31), amount_cents=123_400, currency="EUR"),
        Holding(profile_id=pid, account_id=acc.id, ticker="AI.PA", name="Air Liquide", quantity=2,
                cost_basis_cents=30_000, currency="EUR", asset_type="stock"),
    ])
    await db_session.commit()

    async def history(ticker, period="1y"):
        return [{"date": "2026-07-31", "close": 100.0}, {"date": "2026-08-18", "close": 150.0}]

    monkeypatch.setattr(md, "fetch_historical_prices", history)
    series = (await client.get("/api/investments/total-series", headers=h)).json()
    assert [(p["month"], p["PEA Test"]) for p in series] == [("2026-07", 20_000), ("2026-08", 30_000)]
