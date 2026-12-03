"""The account a bank file belongs to, read from the file itself.

On 2026-12-03 a UBS file (CHF) opened on a Crédit Mutuel account (EUR): the UBS
profile had no remembered account yet, so the review fell back to the first
current account and none of the UBS-bound rules ran (22 of 40 rows would have
been categorised in the right account, 0 were). Two Crédit Mutuel accounts sharing
one profile could not be told apart either (`bleu.csv` landed in Eurocompte).
"""
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models import Account, AccountType, BankProfile
from services.import_account import file_currency

HEADER = "Date;Libelle;Debit;Credit;Solde;Devise"
MAPPING = {"date": "Date", "description": "Libelle", "debit": "Debit", "credit": "Credit", "balance": "Solde"}


def _csv(*rows: str, header: str = HEADER) -> str:
    return header + "\n" + "\n".join(rows) + "\n"


# Two months of one account: October (imported before), then November.
OCTOBER = _csv("2026-10-30;COOP;12,50;;987,50;CHF", "2026-10-31;SALAIRE;;100,00;1087,50;CHF")
NOVEMBER = _csv("2026-11-02;MIGROS;7,50;;1080,00;CHF", "2026-11-03;SBB;30,00;;1050,00;CHF")
OVERLAP = _csv("2026-10-31;SALAIRE;;100,00;1087,50;CHF", "2026-11-02;MIGROS;7,50;;1080,00;CHF")


def _h(seed_data) -> dict:
    return {"X-Profile-Id": str(seed_data["profile"].id)}


async def _setup(db: AsyncSession, seed_data) -> dict:
    pid = seed_data["profile"].id
    ubs = Account(profile_id=pid, name="UBS", bank_name="UBS", account_type=AccountType.courant, currency="CHF")
    savings = Account(profile_id=pid, name="Épargne UBS", bank_name="UBS", account_type=AccountType.courant, currency="CHF")
    bank = BankProfile(profile_id=pid, name="UBS", column_mapping=MAPPING, date_format="%Y-%m-%d",
                       delimiter=";", encoding="utf-8",
                       detection_fingerprint={"columns": ["Date", "Libelle", "Debit", "Credit", "Solde"]})
    db.add_all([ubs, savings, bank])
    await db.commit()
    for x in (ubs, savings, bank):
        await db.refresh(x)
    return {"ubs": ubs, "savings": savings, "bank": bank}


async def _import(client, seed_data, account_id: int, profile_id: int, csv: str):
    r = await client.post("/api/upload/confirm", headers=_h(seed_data), files={"file": ("UBS.csv", csv, "text/csv")},
                          data={"account_id": str(account_id), "profile_id": str(profile_id)})
    assert r.status_code == 200, r.text


async def _detect(client, seed_data, csv: str) -> dict:
    r = await client.post("/api/upload/detect", headers=_h(seed_data), files={"file": ("UBS.csv", csv, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_currency_is_read_from_an_unmapped_column():
    class P:
        column_mapping = MAPPING
        encoding = "utf-8"
        delimiter = ";"
    assert file_currency(OCTOBER.encode(), P()) == "CHF"
    assert file_currency("﻿".encode() + OCTOBER.encode(), P()) == "CHF"            # with a BOM, as UBS writes it
    assert file_currency(_csv("2026-10-30;COOP;12,50;;987,50", header="Date;Libelle;Debit;Credit;Solde").encode(), P()) is None


async def test_rows_already_in_an_account_name_it(client: AsyncClient, seed_data, db_session: AsyncSession):
    s = await _setup(db_session, seed_data)
    await _import(client, seed_data, s["ubs"].id, s["bank"].id, OCTOBER)
    body = await _detect(client, seed_data, OVERLAP)
    assert body["file_currency"] == "CHF"
    assert body["suggested_account"] == {"account_id": s["ubs"].id, "duplicates": 1, "balance": False}


async def test_a_balance_that_continues_names_the_account(client: AsyncClient, seed_data, db_session: AsyncSession):
    s = await _setup(db_session, seed_data)
    await _import(client, seed_data, s["ubs"].id, s["bank"].id, OCTOBER)       # ends at 1087,50
    await _import(client, seed_data, s["savings"].id, s["bank"].id,
                  _csv("2026-10-29;INTERETS;;3,00;5003,00;CHF"))               # same bank, another balance
    body = await _detect(client, seed_data, NOVEMBER)                         # starts from 1087,50
    assert body["suggested_account"] == {"account_id": s["ubs"].id, "duplicates": 0, "balance": True}


async def test_no_evidence_no_suggestion(client: AsyncClient, seed_data, db_session: AsyncSession):
    await _setup(db_session, seed_data)
    body = await _detect(client, seed_data, NOVEMBER)
    assert body["detected"] and body["suggested_account"] is None


async def test_an_account_in_another_currency_is_never_suggested(client: AsyncClient, seed_data, db_session: AsyncSession):
    """The evening's case: the CHF rows were imported into the EUR account by
    mistake, so that account now holds duplicates of them — it must not be
    proposed for the same file again. The CHF account's balance continues."""
    s = await _setup(db_session, seed_data)
    await _import(client, seed_data, s["ubs"].id, s["bank"].id, OCTOBER)
    await _import(client, seed_data, seed_data["account_courant"].id, s["bank"].id, NOVEMBER)   # EUR, wrong
    body = await _detect(client, seed_data, NOVEMBER)
    assert body["suggested_account"] == {"account_id": s["ubs"].id, "duplicates": 0, "balance": True}


async def test_a_tie_suggests_nothing(client: AsyncClient, seed_data, db_session: AsyncSession):
    s = await _setup(db_session, seed_data)
    await _import(client, seed_data, s["ubs"].id, s["bank"].id, OCTOBER)
    await _import(client, seed_data, s["savings"].id, s["bank"].id, OCTOBER)
    assert (await _detect(client, seed_data, OCTOBER))["suggested_account"] is None


async def test_another_profiles_accounts_are_never_suggested(client: AsyncClient, seed_data, extra_profile, db_session: AsyncSession):
    s = await _setup(db_session, seed_data)
    theirs = Account(profile_id=extra_profile.id, name="UBS", bank_name="UBS", account_type=AccountType.courant, currency="CHF")
    db_session.add(theirs)
    await db_session.commit()
    await _import(client, seed_data, s["ubs"].id, s["bank"].id, OCTOBER)
    body = await _detect(client, seed_data, OVERLAP)
    assert body["suggested_account"]["account_id"] == s["ubs"].id


async def test_the_preview_says_the_files_currency(client: AsyncClient, seed_data, db_session: AsyncSession):
    s = await _setup(db_session, seed_data)
    r = await client.post("/api/upload/parse-preview", headers=_h(seed_data),
                          files={"file": ("UBS.csv", NOVEMBER, "text/csv")},
                          data={"profile_id": str(s["bank"].id), "account_id": str(seed_data["account_courant"].id)})
    assert r.status_code == 200, r.text
    assert r.json()["file_currency"] == "CHF"
