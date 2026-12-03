"""Transactions → Imports: what each import brought, and undoing one.

On 2026-12-03 a UBS file went into a Crédit Mutuel account and nothing could take
it back out: deleting by hand would have mixed with that account's own rows of the
same days. An import is now listed with what is left of it, and undone as a whole.
"""
import json

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Account, AccountType, ImportBatch, Transaction

pytestmark = pytest.mark.asyncio

MAPPING = json.dumps({"date": "Date", "description": "Libelle", "amount": "Montant"})


def _csv(*rows: str) -> str:
    return "Date;Libelle;Montant\n" + "\n".join(rows) + "\n"


def _h(seed_data) -> dict:
    return {"X-Profile-Id": str(seed_data["profile"].id)}


async def _import(client, seed_data, account_id: int, csv: str, name: str = "releve.csv") -> dict:
    r = await client.post("/api/upload/confirm", headers=_h(seed_data),
                          files={"file": (name, csv, "text/csv")},
                          data={"account_id": str(account_id), "column_mapping": MAPPING,
                                "date_format": "%Y-%m-%d", "delimiter": ";", "encoding": "utf-8"})
    assert r.status_code == 200, r.text
    return r.json()


async def _second_account(db: AsyncSession, seed_data, currency: str = "CHF") -> Account:
    acc = Account(profile_id=seed_data["profile"].id, name="UBS Test", bank_name="UBS",
                  account_type=AccountType.courant, currency=currency)
    db.add(acc)
    await db.commit()
    await db.refresh(acc)
    return acc


async def test_confirm_says_which_import_it_made(client: AsyncClient, seed_data):
    first = await _import(client, seed_data, seed_data["account_courant"].id, _csv("2026-11-02;COOP;-12,50"))
    assert first["imported"] == 1 and isinstance(first["batch_id"], int)
    again = await _import(client, seed_data, seed_data["account_courant"].id, _csv("2026-11-02;COOP;-12,50"))
    assert again["imported"] == 0 and again["batch_id"] is None      # nothing imported, nothing to undo


async def test_imports_are_listed_most_recent_first_with_what_is_left(client: AsyncClient, seed_data, db_session: AsyncSession):
    courant = seed_data["account_courant"]
    ubs = await _second_account(db_session, seed_data)
    a = await _import(client, seed_data, courant.id, _csv("2026-11-02;COOP;-12,50", "2026-11-03;MIGROS;-8,00"), "eurocompte.csv")
    b = await _import(client, seed_data, ubs.id, _csv("2026-11-04;SBB;-30,00"), "UBS.csv")
    # One row of the first import is categorised by hand, one is deleted.
    rows = (await db_session.execute(select(Transaction).where(Transaction.import_batch_id == a["batch_id"])
                                     .order_by(Transaction.date))).scalars().all()
    r = await client.put(f"/api/transactions/{rows[0].id}", headers=_h(seed_data),
                         json={"category_id": seed_data["cat_courses"].id})
    assert r.status_code == 200, r.text
    await client.delete(f"/api/transactions/{rows[1].id}", headers=_h(seed_data))

    body = (await client.get("/api/upload/batches", headers=_h(seed_data))).json()
    assert body["total"] == 2
    latest, older = body["items"]
    assert (latest["id"], latest["filename"], latest["account_name"], latest["account_currency"]) == (b["batch_id"], "UBS.csv", "UBS Test", "CHF")
    assert (latest["transactions"], latest["categorized"], latest["edited"]) == (1, 0, 0)
    assert (older["id"], older["transactions"], older["categorized"], older["edited"]) == (a["batch_id"], 1, 1, 1)

    only_ubs = (await client.get("/api/upload/batches", params={"account_ids": str(ubs.id)}, headers=_h(seed_data))).json()
    assert [i["id"] for i in only_ubs["items"]] == [b["batch_id"]]


async def test_an_import_with_nothing_left_is_not_listed(client: AsyncClient, seed_data, db_session: AsyncSession):
    a = await _import(client, seed_data, seed_data["account_courant"].id, _csv("2026-11-02;COOP;-12,50"))
    txn = (await db_session.execute(select(Transaction).where(Transaction.import_batch_id == a["batch_id"]))).scalar_one()
    await client.delete(f"/api/transactions/{txn.id}", headers=_h(seed_data))
    assert (await client.get("/api/upload/batches", headers=_h(seed_data))).json() == {"items": [], "total": 0}


async def test_undo_removes_that_import_and_nothing_else(client: AsyncClient, seed_data, db_session: AsyncSession):
    courant = seed_data["account_courant"]
    # The account's own rows of the same days (eurocompte.csv), then the wrong file.
    own = await _import(client, seed_data, courant.id, _csv("2026-12-01;COOP;-16,25", "2026-12-02;LOYER;-900,00"), "eurocompte.csv")
    wrong = await _import(client, seed_data, courant.id, _csv("2026-12-01;MIGROS;-9,40", "2026-12-02;SBB;-6,00", "2026-12-03;DECATHLON;-8,40"), "UBS.csv")

    r = await client.delete(f"/api/upload/batches/{wrong['batch_id']}", headers=_h(seed_data))
    assert r.status_code == 200, r.text
    assert r.json() == {"removed": 3, "unpaired": 0}

    left = (await db_session.execute(select(Transaction.description).where(Transaction.account_id == courant.id))).scalars().all()
    assert sorted(left) == ["COOP", "LOYER"]
    assert (await db_session.get(ImportBatch, wrong["batch_id"])) is None
    assert (await db_session.get(ImportBatch, own["batch_id"])) is not None
    # The same file imports again (here into the same account: the hashes are free again).
    assert (await _import(client, seed_data, courant.id, _csv("2026-12-01;MIGROS;-9,40"), "UBS.csv"))["imported"] == 1


async def test_undo_unpairs_a_transfer_the_wrong_rows_had_been_matched_with(client: AsyncClient, seed_data, db_session: AsyncSession):
    courant = seed_data["account_courant"]
    ubs = await _second_account(db_session, seed_data, currency="EUR")
    kept = await _import(client, seed_data, ubs.id, _csv("2026-12-01;VIREMENT VERS COMPTE COURANT TEST;-500,00"), "ubs.csv")
    wrong = await _import(client, seed_data, courant.id, _csv("2026-12-01;VIREMENT DE UBS TEST;500,00"), "courant.csv")
    pair = (await db_session.execute(select(Transaction).where(Transaction.import_batch_id == kept["batch_id"]))).scalar_one()
    await db_session.refresh(pair)
    assert pair.is_internal_transfer and pair.transfer_pair_id is not None   # the detector paired them
    pair_id = pair.id

    r = await client.delete(f"/api/upload/batches/{wrong['batch_id']}", headers=_h(seed_data))
    assert r.json() == {"removed": 1, "unpaired": 1}
    db_session.expire_all()
    pair = await db_session.get(Transaction, pair_id)
    assert pair.transfer_pair_id is None and pair.is_internal_transfer is False


async def test_undo_and_list_stay_within_the_profile(client: AsyncClient, seed_data, extra_profile, db_session: AsyncSession):
    a = await _import(client, seed_data, seed_data["account_courant"].id, _csv("2026-11-02;COOP;-12,50"))
    other = {"X-Profile-Id": str(extra_profile.id)}
    assert (await client.get("/api/upload/batches", headers=other)).json()["total"] == 0
    r = await client.delete(f"/api/upload/batches/{a['batch_id']}", headers=other)
    assert r.status_code == 404 and r.json()["detail"] == "Import introuvable"
    count = (await db_session.execute(select(func.count(Transaction.id)).where(Transaction.import_batch_id == a["batch_id"]))).scalar()
    assert count == 1
