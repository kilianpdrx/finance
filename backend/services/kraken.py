"""Kraken: crypto balances read with a key that can only QUERY FUNDS, prices and
history from Kraken's public market data.

The sync reads what the account holds, coin by coin, and keeps one position per
coin in the investment account the user chose (`kraken_account_id`). Kraken is
the authority on quantities; it gives no purchase price, so a new coin's cost is
unknown until the user types a PRU — and that PRU is kept from then on.

- **Read-only, checked as far as Kraken allows.** The secret is stored in the
  database, and so in every backup. Kraken has no endpoint that tells a key's
  permissions, so the one that lets money leave is PROBED: `WithdrawMethods`
  needs « Withdraw Funds » and changes nothing; a key it answers is refused
  before anything is read. Trading could only be probed through `AddOrder`,
  which this module never calls: the Paramètres tab asks for « Query Funds »
  only and says that trading is not checked.
- **All or nothing.** Every balance comes from one `Balance` call, read in full
  before anything is written. Staked and earning balances are in it as
  suffixed assets (`DOT.S`, `ETH2.S`, `USDT.F`, `SOL.B`…) and are added to their
  coin. `Earn/Allocations` is NOT read on top: whether it overlaps `Balance` is
  undocumented, and counting a coin twice is worse than a note.
- **Nothing dropped silently.** Assets the sync does not take (tokenized stocks
  `.T`, unknown suffixes) are named in the preview; coins worth under 1 € or
  with no euro price on Kraken are counted and named.
- **Secrets stay out of messages.** The key and the signature travel in headers:
  errors are re-raised `from None` with a French message and nothing of the
  request (same rule as `ibkr_flex.FlexError`).

Prices are in EUR, through Kraken's own pairs (`eur_route`). A coin can be worth
less than a cent, so a Kraken price is stored in the price cache as FRACTIONAL
cents per unit; every amount computed from it is rounded to whole cents.
"""

import base64
import binascii
import hashlib
import hmac
import logging
import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import httpx
from cachetools import TTLCache
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from models import Account, AccountType, Holding
from services.base_currency import ALLOWED_CURRENCIES
from services.ibkr_flex import get_setting, set_setting

logger = logging.getLogger(__name__)

KRAKEN = "kraken"                       # Holding.sync_source of a synced position
BASE_URL = os.environ.get("KRAKEN_BASE_URL", "https://api.kraken.com").rstrip("/")
HTTP_TIMEOUT = 20.0
QUOTE = "EUR"                           # every Kraken price is stated in euros
SMALL_CENTS = 100                       # a coin worth less than 1 € is not a position
COST_REVIEW_GROWTH = 0.01               # earn rewards grow a quantity by far less between syncs

KEY = "kraken_api_key"
SECRET = "kraken_api_secret"
ACCOUNT = "kraken_account_id"
AUTO_SYNC = "kraken_auto_sync"
LAST_SYNC = "kraken_last_sync"
LAST_STATUS = "kraken_last_sync_status"

# Balances of a coin that is staked or earning: `.S` staked, `.M` opt-in
# rewards, `.F` auto-earn, `.B` yield-bearing, `.P` parachain-bonded.
EARN_SUFFIXES = frozenset({"S", "M", "F", "B", "P"})
# Kraken's own codes for coins everyone else names otherwise.
ALIASES = {"XBT": "BTC", "XDG": "DOGE", "ETH2": "ETH"}
# Kraken's API gives no coin names: the common ones, else the code.
NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "DOT": "Polkadot", "ADA": "Cardano",
    "XRP": "XRP", "DOGE": "Dogecoin", "LTC": "Litecoin", "LINK": "Chainlink", "AVAX": "Avalanche",
    "ATOM": "Cosmos", "POL": "Polygon", "MATIC": "Polygon", "USDT": "Tether", "USDC": "USD Coin",
    "TRX": "TRON", "XMR": "Monero", "XLM": "Stellar", "ALGO": "Algorand", "KSM": "Kusama",
    "SHIB": "Shiba Inu", "UNI": "Uniswap", "NEAR": "NEAR Protocol", "TAO": "Bittensor",
    "SUI": "Sui", "TON": "Toncoin", "BCH": "Bitcoin Cash", "ETC": "Ethereum Classic",
}

_PERMISSION_ERRORS = frozenset({"EGeneral:Permission denied", "EAccount:Invalid permissions"})


class KrakenError(Exception):
    """A Kraken failure, with a French message fit for the user.

    `kind`: 'config' (the user must fix the key, the secret or the account: 400),
    'rate_limit' (429), 'transient' (Kraken down or unreachable: 502)."""

    def __init__(self, message: str, kind: str = "transient", code: Optional[str] = None):
        super().__init__(message)
        self.kind = kind
        self.code = code            # Kraken's own error string, when it gave one


def _client() -> httpx.AsyncClient:
    # One indirection so the tests can hand in a MockTransport.
    return httpx.AsyncClient(base_url=BASE_URL, timeout=HTTP_TIMEOUT)


def _num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ── Requests ─────────────────────────────────────────────────────────────────

def sign(path: str, nonce: str, body: str, secret: str) -> str:
    """Kraken's API-Sign: HMAC-SHA512 of path + SHA256(nonce + body), keyed with
    the base64-decoded secret, base64-encoded."""
    try:
        key = base64.b64decode(secret, validate=True)
    except (binascii.Error, ValueError):
        raise KrakenError("La clé privée Kraken n'est pas valide : recopiez-la en entier.", "config") from None
    digest = hashlib.sha256((nonce + body).encode()).digest()
    return base64.b64encode(hmac.new(key, path.encode() + digest, hashlib.sha512).digest()).decode()


def _error(code: str) -> KrakenError:
    if code == "EAPI:Invalid key":
        return KrakenError("Kraken refuse la clé API : vérifiez-la et, si vous avez restreint les adresses IP, "
                           "que celle de cet ordinateur en fait partie.", "config", code)
    if code == "EAPI:Invalid signature":
        return KrakenError("Kraken refuse la signature : vérifiez la clé privée.", "config", code)
    if code == "EAPI:Invalid nonce":
        return KrakenError("Kraken refuse la requête (nonce) : cette clé sert-elle aussi à un autre programme ? "
                           "Créez-en une réservée à cette application.", "config", code)
    if code in _PERMISSION_ERRORS:
        return KrakenError("Cette clé n'a pas la permission nécessaire : cochez « Query Funds » dans Kraken.",
                           "config", code)
    if "Rate limit" in code or "Too many requests" in code or code == "EGeneral:Temporary lockout":
        return KrakenError("Kraken limite les requêtes : réessayez dans quelques minutes.", "rate_limit", code)
    if code.startswith("EService:"):
        return KrakenError("Kraken est indisponible : réessayez plus tard.", "transient", code)
    return KrakenError(f"Kraken a répondu : {code}.", "transient", code)


async def _send(client: httpx.AsyncClient, method: str, url: str,
                content: Optional[str] = None, headers: Optional[dict] = None):
    """One request; any failure becomes a KrakenError with nothing of the request.
    Kraken reports its errors in the body (`error`), usually with a 200."""
    try:
        resp = await client.request(method, url, content=content, headers=headers)
    except httpx.HTTPError:
        raise KrakenError("Kraken ne répond pas : réessayez plus tard.") from None
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    errors = payload.get("error") if isinstance(payload, dict) else None
    if errors:
        raise _error(str(errors[0]))
    if resp.status_code == 429:
        raise KrakenError("Kraken limite les requêtes : réessayez dans quelques minutes.", "rate_limit")
    if resp.status_code != 200:
        raise KrakenError(f"Kraken a répondu {resp.status_code}.")
    if not isinstance(payload, dict) or "result" not in payload:
        raise KrakenError("Réponse de Kraken illisible.")
    return payload["result"]


_last_nonce = 0


def _nonce() -> str:
    """Milliseconds, strictly increasing even for two calls in the same one:
    Kraken refuses a nonce that is not above the last one it saw for the key."""
    global _last_nonce
    _last_nonce = max(int(time.time() * 1000), _last_nonce + 1)
    return str(_last_nonce)


class Private:
    """Private requests with one key."""

    def __init__(self, client: httpx.AsyncClient, key: str, secret: str):
        self.client, self.key, self.secret = client, key, secret

    async def __call__(self, endpoint: str, **params):
        path = f"/0/private/{endpoint}"
        nonce = _nonce()
        body = urlencode({"nonce": nonce, **params})
        headers = {"API-Key": self.key, "API-Sign": sign(path, nonce, body, self.secret),
                   "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
        return await _send(self.client, "POST", path, content=body, headers=headers)


Call = Callable[..., Awaitable]


async def check_read_only(call: Call) -> dict:
    """Refuse a key that can withdraw, then read the balances (see the module
    docstring). Returns the raw `Balance` answer."""
    try:
        await call("WithdrawMethods")
    except KrakenError as e:
        if e.code not in _PERMISSION_ERRORS:
            raise                    # unreachable, wrong key…: never taken as "read-only"
    else:
        raise KrakenError(
            "Cette clé peut aussi retirer des fonds. Créez une clé qui n'a que « Query Funds » : elle est "
            "enregistrée dans la base et dans chaque sauvegarde.", "config")
    try:
        return await call("Balance")
    except KrakenError as e:
        if e.code in _PERMISSION_ERRORS:
            raise KrakenError("Cette clé ne peut pas lire les soldes : cochez « Query Funds » dans Kraken.",
                              "config", e.code) from None
        raise


# ── Asset codes ──────────────────────────────────────────────────────────────

_assets_cache: TTLCache = TTLCache(maxsize=1, ttl=24 * 3600)
_pairs_cache: TTLCache = TTLCache(maxsize=1, ttl=24 * 3600)
_history_cache: TTLCache = TTLCache(maxsize=200, ttl=3600)


async def _altnames(client: httpx.AsyncClient) -> dict[str, str]:
    """Kraken's internal asset names → their short names ('XXBT' → 'XBT')."""
    if "assets" not in _assets_cache:
        assets = await _send(client, "GET", "/0/public/Assets")
        _assets_cache["assets"] = {k.upper(): (v.get("altname") or k).upper() for k, v in assets.items()}
    return _assets_cache["assets"]


def canonical(asset: str, altnames: dict[str, str]) -> Optional[str]:
    """The coin a balance is in: 'XXBT' → 'BTC', 'DOT.S' → 'DOT', 'ETH2.S' →
    'ETH', 'ZEUR' → 'EUR'. None for what is not a coin held (tokenized stocks
    `.T`, a suffix this module does not know)."""
    base, dot, suffix = asset.upper().partition(".")
    if dot and suffix not in EARN_SUFFIXES:
        return None
    code = altnames.get(base, base)
    return ALIASES.get(code, code)


# ── Balances ─────────────────────────────────────────────────────────────────

@dataclass
class Balances:
    quantities: dict[str, float]                        # coin → total, earning balances included
    unread: list[str] = field(default_factory=list)     # assets held that the sync does not take


def parse_balances(raw: dict, altnames: dict[str, str]) -> Balances:
    qty: dict[str, float] = defaultdict(float)
    unread: list[str] = []
    for asset, amount in raw.items():
        value = _num(amount)
        if value <= 0:
            continue
        coin = canonical(asset, altnames)
        if coin is None:
            unread.append(asset)
        else:
            qty[coin] += value
    return Balances({a: q for a, q in qty.items() if q > 0}, sorted(unread))


# ── Prices and history (public market data) ──────────────────────────────────

async def _trading_pairs(client: httpx.AsyncClient) -> dict[tuple[str, str], str]:
    """(base coin, quote coin) → Kraken pair name, for pairs currently online."""
    if "pairs" not in _pairs_cache:
        altnames = await _altnames(client)
        pairs = await _send(client, "GET", "/0/public/AssetPairs")
        out: dict[tuple[str, str], str] = {}
        for name, p in pairs.items():
            if name.endswith(".d") or p.get("status", "online") != "online":
                continue
            base, quote = canonical(p.get("base", ""), altnames), canonical(p.get("quote", ""), altnames)
            if base and quote:
                out.setdefault((base, quote), name)
        _pairs_cache["pairs"] = out
    return _pairs_cache["pairs"]


def eur_route(asset: str, pairs: dict[tuple[str, str], str]) -> Optional[list[tuple[str, int]]]:
    """How to price `asset` in euros from Kraken pairs: a product of pair
    prices, each raised to ±1. [] for the euro itself, None when no route."""
    a = asset.upper()
    if a == QUOTE:
        return []
    for route in (
        [((a, QUOTE), 1)],                                  # BTC/EUR
        [((QUOTE, a), -1)],                                 # EUR/USD → USD
        [((a, "USD"), 1), ((QUOTE, "USD"), -1)],            # via the dollar
        [((a, "USDT"), 1), (("USDT", QUOTE), 1)],           # via the dollar stablecoin
        [((a, "BTC"), 1), (("BTC", QUOTE), 1)],             # via bitcoin
    ):
        if all(leg in pairs for leg, _ in route):
            return [(pairs[leg], power) for leg, power in route]
    return None


async def eur_prices(assets) -> dict[str, float]:
    """Price of one unit of each coin, in euros. A coin with no route is absent."""
    async with _client() as client:
        pairs = await _trading_pairs(client)
        routes = {a.upper(): eur_route(a, pairs) for a in assets}
        needed = sorted({sym for r in routes.values() if r for sym, _ in r})
        last: dict[str, float] = {}
        if needed:
            ticker = await _send(client, "GET", f"/0/public/Ticker?{urlencode({'pair': ','.join(needed)})}")
            last = {name: _num((t.get("c") or [0])[0]) for name, t in ticker.items()}
    out: dict[str, float] = {}
    for asset, route in routes.items():
        if route is None or any(last.get(sym, 0) <= 0 for sym, _ in route):
            continue
        price = 1.0
        for sym, power in route:
            price *= last[sym] ** power
        out[asset] = price
    return out


_PERIOD_DAYS = {"1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731, "5y": 1827}


async def eur_history(asset: str, period: str = "1y") -> list[dict]:
    """Daily closes of `asset` in euros ([{date, close}]), weekly beyond 720
    days (the most Kraken returns at once). [] when there is no route."""
    key = (asset.upper(), period)
    if key in _history_cache:
        return _history_cache[key]
    days = _PERIOD_DAYS.get(period, 366)
    interval = 1440 if days <= 720 else 10080
    since = (date.today() - timedelta(days=days)).isoformat()
    async with _client() as client:
        route = eur_route(asset, await _trading_pairs(client))
        if not route:
            return []
        legs = []
        for sym, power in route:
            res = await _send(client, "GET", f"/0/public/OHLC?{urlencode({'pair': sym, 'interval': interval})}")
            candles = next((v for k, v in res.items() if k != "last"), [])
            legs.append(({datetime.fromtimestamp(int(c[0]), tz=timezone.utc).date().isoformat(): _num(c[4])
                          for c in candles}, power))
    dates = sorted(d for d in set.intersection(*(set(closes) for closes, _ in legs)) if d >= since)
    series = []
    for d in dates:
        close = 1.0
        for closes, power in legs:
            close *= closes[d] ** power
        series.append({"date": d, "close": close})
    _history_cache[key] = series
    return series


async def store_prices(db: AsyncSession, prices: dict[str, float]) -> None:
    """Write Kraken prices to the price cache under their own keys (`price_key`)."""
    now = datetime.utcnow()
    for asset, price in prices.items():
        await db.execute(text(
            "INSERT OR REPLACE INTO price_cache (ticker, price_cents, currency, fetched_at, source) "
            "VALUES (:ticker, :price_cents, :currency, :fetched_at, 'live')"
        ), {"ticker": price_key_for(asset), "price_cents": price * 100, "currency": QUOTE, "fetched_at": now})


def price_key_for(asset: str) -> str:
    """Price-cache key of a Kraken coin. Never the bare code: Yahoo's "BTC" is
    a NYSE-listed ETF, and the two must not share a price."""
    return f"KRAKEN:{asset.upper()}"


# ── The sync ─────────────────────────────────────────────────────────────────

@dataclass
class Line:
    asset: str
    name: str
    is_cash: bool
    quantity: float
    previous_quantity: Optional[float]
    price_cents: Optional[float]        # one unit, in euros (fractional for small coins)
    value_cents: Optional[int]          # in euros
    status: str                         # new | updated | unchanged | removed
    review_cost: bool = False           # bought more since the PRU was typed
    holding_id: Optional[int] = None


@dataclass
class Plan:
    account_id: int
    lines: list[Line]
    small_count: int
    small_cents: int
    unpriced: list[str]
    unread: list[str]                       # assets held that the sync does not take
    prices: dict[str, float]                # euros per unit, written to the price cache with the plan

    @property
    def total_cents(self) -> int:
        return sum(ln.value_cents or 0 for ln in self.lines if ln.status != "removed")


async def status(db: AsyncSession, pid: int) -> dict:
    """For the Paramètres tab and the sync button. Never the key or the secret."""
    acct = await get_setting(db, pid, ACCOUNT)
    return {
        "configured": bool(await get_setting(db, pid, KEY) and await get_setting(db, pid, SECRET)
                           and acct and acct.isdigit()),
        "has_key": bool(await get_setting(db, pid, KEY)),
        "has_secret": bool(await get_setting(db, pid, SECRET)),
        "account_id": int(acct) if acct and acct.isdigit() else None,
        "auto_sync": (await get_setting(db, pid, AUTO_SYNC)) == "true",
        "last_sync": await get_setting(db, pid, LAST_SYNC),
        "last_status": await get_setting(db, pid, LAST_STATUS),
    }


async def _credentials(db: AsyncSession, pid: int) -> tuple[str, str]:
    key, secret = await get_setting(db, pid, KEY), await get_setting(db, pid, SECRET)
    if not key or not secret:
        raise KrakenError("Kraken n'est pas configuré : enregistrez la clé API et la clé privée.", "config")
    return key, secret


async def _target_account(db: AsyncSession, pid: int) -> Account:
    raw = await get_setting(db, pid, ACCOUNT)
    acc = await db.get(Account, int(raw)) if raw and raw.isdigit() else None
    if (acc is None or acc.profile_id != pid or not acc.is_active
            or acc.account_type != AccountType.investissement):
        raise KrakenError("Choisissez le compte d'investissement qui reçoit les positions Kraken.", "config")
    return acc


async def test_connection(db: AsyncSession, pid: int) -> dict:
    """The key works, can read the balances and cannot withdraw."""
    key, secret = await _credentials(db, pid)
    async with _client() as client:
        await check_read_only(Private(client, key, secret))
    return {"read_only": True}


async def build_plan(db: AsyncSession, pid: int) -> Plan:
    """Read Kraken and work out what a sync would change. Writes nothing."""
    from routers.investments import CASH_NAME

    acc = await _target_account(db, pid)
    key, secret = await _credentials(db, pid)
    async with _client() as client:
        raw = await check_read_only(Private(client, key, secret))
        balances = parse_balances(raw, await _altnames(client))
    existing = (await db.execute(
        select(Holding).where(Holding.account_id == acc.id, Holding.profile_id == pid)
    )).scalars().all()
    synced = {h.ticker.upper(): h for h in existing if h.sync_source == KRAKEN}
    prices = await eur_prices(set(balances.quantities) | {_code(h) for h in synced.values()})

    # A position typed by hand with the same code is adopted rather than
    # colliding with it on the (account, ticker) constraint.
    by_ticker = {h.ticker.upper(): h for h in existing}
    lines: list[Line] = []
    small_count = small_cents = 0
    unpriced: list[str] = []
    kept: set[int] = set()
    for asset, qty in sorted(balances.quantities.items()):
        is_cash = asset in ALLOWED_CURRENCIES
        price = prices.get(asset)
        if price is None and not is_cash:
            unpriced.append(asset)
            continue
        value = round(qty * price * 100) if price is not None else None
        if (value if value is not None else round(qty * 100)) < SMALL_CENTS:
            small_count += 1
            small_cents += value or 0
            continue
        ex = synced.get(_ticker(asset)) or by_ticker.get(_ticker(asset))
        if ex is not None:
            kept.add(ex.id)
        same = ex is not None and abs(ex.quantity - qty) <= 1e-9 * max(1.0, qty)
        lines.append(Line(
            asset=asset,
            name=ex.name if ex is not None else (CASH_NAME if is_cash else NAMES.get(asset, asset)),
            is_cash=is_cash,
            quantity=qty,
            previous_quantity=ex.quantity if ex is not None else None,
            price_cents=price * 100 if price is not None else None,
            value_cents=value,
            status="new" if ex is None else ("unchanged" if same and ex.sync_source == KRAKEN else "updated"),
            review_cost=(ex is not None and not is_cash and ex.cost_basis_cents is not None
                         and qty > ex.quantity * (1 + COST_REVIEW_GROWTH)),
            holding_id=ex.id if ex is not None else None,
        ))
    for h in synced.values():
        if h.id in kept:
            continue
        price = prices.get(_code(h))
        lines.append(Line(
            asset=_code(h), name=h.name, is_cash=h.asset_type == "cash", quantity=0.0,
            previous_quantity=h.quantity, price_cents=price * 100 if price is not None else None,
            value_cents=round(h.quantity * price * 100) if price is not None else None,
            status="removed", holding_id=h.id,
        ))
    return Plan(acc.id, lines, small_count, small_cents, unpriced, balances.unread, prices)


def _ticker(asset: str) -> str:
    """Coin code → ticker of the position: the coin's code, or CASH.EUR for euros."""
    return f"CASH.{asset}" if asset in ALLOWED_CURRENCIES else asset


def _code(h: Holding) -> str:
    return h.ticker.upper().removeprefix("CASH.")


async def apply_plan(db: AsyncSession, pid: int, plan: Plan) -> dict:
    """Write a plan. Kraken is the authority on quantities; a known cost keeps
    its PRU (cost per unit) as the quantity changes. Does NOT commit."""
    from routers.investments import CASH_ASSET_TYPE, _normalize_cash_holding

    created = updated = removed = 0
    today = date.today()
    for ln in plan.lines:
        h = await db.get(Holding, ln.holding_id) if ln.holding_id else None
        if ln.status == "removed":
            if h is not None:
                await db.delete(h)
                removed += 1
            continue
        if h is None:
            h = Holding(
                account_id=plan.account_id, profile_id=pid, ticker=_ticker(ln.asset), name=ln.name,
                quantity=ln.quantity, cost_basis_cents=None, currency=ln.asset if ln.is_cash else QUOTE,
                asset_type=CASH_ASSET_TYPE if ln.is_cash else "crypto", added_date=today, sync_source=KRAKEN,
            )
            _normalize_cash_holding(h)
            db.add(h)
            created += 1
            continue
        if ln.status == "unchanged":
            continue
        if h.sync_source != KRAKEN and not ln.is_cash and h.currency != QUOTE:
            # Adopted from a hand-made line priced in another currency: its cost
            # was in that currency, and is not converted on a guess.
            h.cost_basis_cents = None
        elif h.cost_basis_cents is not None and not ln.is_cash and h.quantity > 0:
            h.cost_basis_cents = round(h.cost_basis_cents * ln.quantity / h.quantity)
        h.quantity = ln.quantity
        h.sync_source = KRAKEN
        if not ln.is_cash:
            h.currency, h.asset_type, h.price_locked = QUOTE, "crypto", False
        _normalize_cash_holding(h)
        updated += 1
    await store_prices(db, {a: p for a, p in plan.prices.items() if a not in ALLOWED_CURRENCIES})
    return {"created": created, "updated": updated, "removed": removed}


async def record(db: AsyncSession, pid: int, ok: bool, detail: str) -> None:
    await set_setting(db, pid, LAST_SYNC, datetime.utcnow().isoformat(timespec="seconds"))
    await set_setting(db, pid, LAST_STATUS, f"{'ok' if ok else 'erreur'}: {detail}")
    await db.commit()


def summary(counts: dict) -> str:
    parts = [f"{counts['created']} nouvelle(s)", f"{counts['updated']} mise(s) à jour"]
    if counts["removed"]:
        parts.append(f"{counts['removed']} retirée(s)")
    return ", ".join(parts)


async def sync(db: AsyncSession, pid: int) -> tuple[Plan, dict]:
    """Read Kraken and apply it. Raises KrakenError, after recording it."""
    try:
        plan = await build_plan(db, pid)
    except KrakenError as e:
        await db.rollback()
        await record(db, pid, ok=False, detail=str(e))
        raise
    counts = await apply_plan(db, pid, plan)
    await db.commit()
    await record(db, pid, ok=True, detail=summary(counts))
    return plan, counts
