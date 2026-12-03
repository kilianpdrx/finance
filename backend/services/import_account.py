"""Which account a bank file belongs to — read from the file itself, never guessed.

The review used to open on the bank profile's last account, or failing that on the
first current account: a UBS file (CHF) landed in a Crédit Mutuel account (EUR) and
none of its UBS-bound rules ran. Two Crédit Mutuel accounts sharing one profile
could not be told apart either. What the file can tell instead:

- the currency it declares (a « Devise » column, mapped or not);
- rows already in an account: a bank's export usually overlaps the previous one,
  and the import hash is account-scoped, so a match names the account;
- a balance that continues: the first row's balance BEFORE it equals the last
  balance stored for the account (both banks here print a « Solde » column).

`suggest_account` names an account only when one clearly wins; the interface
falls back to the profile's memory, or to no account at all (the user chooses).
"""
import csv
import io
import re
from collections import Counter
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Account, Transaction
from services.bank_detector import _decode_safe, guess_columns
from utils import generate_import_hash

_CHUNK = 900   # SQLite's variable cap is 999
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def file_currency(file_bytes: bytes, profile) -> str | None:
    """The currency a statement declares in a column — the profile's mapped
    `currency` column, else one whose header reads like it (« Devise »,
    « Currency »…). The most common value, when it looks like an ISO code."""
    try:
        text = _decode_safe(file_bytes, getattr(profile, "encoding", None) or "utf-8")
        rows = list(csv.reader(io.StringIO(text), delimiter=getattr(profile, "delimiter", None) or ";"))
    except (csv.Error, LookupError):
        return None
    if len(rows) < 2:
        return None
    headers = [h.strip().lstrip("﻿") for h in rows[0]]
    mapping = getattr(profile, "column_mapping", None) or {}
    column = mapping.get("currency")
    if column not in headers:
        column = next((h for h, role in guess_columns(headers).items() if role == "currency"), None)
    if column is None:
        return None
    i = headers.index(column)
    values = Counter(r[i].strip().upper() for r in rows[1:] if len(r) > i and _CURRENCY.match(r[i].strip().upper()))
    return values.most_common(1)[0][0] if values else None


def _is_investment(account: Account) -> bool:
    return str(getattr(account.account_type, "value", account.account_type)) == "investissement"


def _balance_before(t) -> int | None:
    if t.balance_after_cents is None:
        return None
    signed = -t.amount_cents if t.is_debit else t.amount_cents
    return t.balance_after_cents - signed


async def _duplicates_per_account(db: AsyncSession, pid: int, transactions: list, accounts: list[Account]) -> dict[int, int]:
    """How many of the file's rows each account already holds. The account-scoped
    hash names its account by construction; a legacy (no-account) hash is
    attributed to the account of the row that carries it."""
    scoped = {a.id: {generate_import_hash(str(t.date), t.description, t.amount_cents, a.id, t.is_debit)
                     for t in transactions} for a in accounts}
    legacy = {t.import_hash for t in transactions}
    wanted = list(set().union(*scoped.values()) | legacy)
    ids = {a.id for a in accounts}
    found: dict[int, int] = {}
    for i in range(0, len(wanted), _CHUNK):
        chunk = wanted[i:i + _CHUNK]
        rows = await db.execute(select(Transaction.account_id, Transaction.import_hash).where(
            Transaction.profile_id == pid, Transaction.import_hash.in_(chunk)))
        for account_id, h in rows:
            if account_id in ids and (h in scoped[account_id] or h in legacy):
                found[account_id] = found.get(account_id, 0) + 1
    return found


async def _balance_continues(db: AsyncSession, account: Account, transactions: list) -> bool:
    """The file's earliest rows start from the balance the account stopped at."""
    dated = [t for t in transactions if t.balance_after_cents is not None]
    if not dated:
        return False
    first_day: date = min(t.date for t in dated)
    starts = {_balance_before(t) for t in dated if t.date == first_day}
    last_day = (await db.execute(select(func.max(Transaction.date)).where(
        Transaction.account_id == account.id, Transaction.balance_after_cents.is_not(None)))).scalar()
    # An account that already reaches into the file's period is a matter of
    # duplicates, not of continuity.
    if last_day is None or last_day > first_day:
        return False
    stops = set((await db.execute(select(Transaction.balance_after_cents).where(
        Transaction.account_id == account.id, Transaction.date == last_day,
        Transaction.balance_after_cents.is_not(None)))).scalars())
    return bool(starts & stops)


async def suggest_account(db: AsyncSession, pid: int, transactions: list, currency: str | None) -> dict | None:
    """The account this file belongs to, with the evidence — or None when no
    account clearly wins. Investment accounts never (their files are positions,
    not statements); when the file declares a currency, only accounts in it."""
    if not transactions:
        return None
    accounts = (await db.execute(select(Account).where(
        Account.profile_id == pid, Account.is_active == True))).scalars().all()  # noqa: E712
    accounts = [a for a in accounts if not _is_investment(a) and (currency is None or a.currency == currency)]
    if not accounts:
        return None

    dups = await _duplicates_per_account(db, pid, transactions, accounts)
    if dups:
        ranked = sorted(dups.items(), key=lambda kv: kv[1], reverse=True)
        if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
            return {"account_id": ranked[0][0], "duplicates": ranked[0][1], "balance": False}
        return None

    continuing = [a.id for a in accounts if await _balance_continues(db, a, transactions)]
    if len(continuing) == 1:
        return {"account_id": continuing[0], "duplicates": 0, "balance": True}
    return None
