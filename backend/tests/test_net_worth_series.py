"""The net worth over time: a month is worth the same whatever the period on
screen, and the dashboard's percentage measures the amount it is printed under."""
from datetime import date, timedelta

from models import Account, AccountBalanceSnapshot, AccountType, LoanDetails, Transaction

TODAY = date.today()
THIS = TODAY.replace(day=1)
LAST_END = THIS - timedelta(days=1)
LAST = LAST_END.replace(day=1)
YEAR_AGO = date(TODAY.year - 1, 1, 1)


def _txn(acc, day, cents, n, **kw):
    return Transaction(profile_id=acc.profile_id, account_id=acc.id, date=day, description=f"OP {n}",
                       amount_cents=abs(cents), currency="EUR", is_debit=cents < 0, import_hash=f"nw-{acc.id}-{n}", **kw)


def _snap(acc, day, cents):
    return AccountBalanceSnapshot(profile_id=acc.profile_id, account_id=acc.id, date=day, amount_cents=cents, currency="EUR")


async def _account(db, seed_data, name, kind=AccountType.courant):
    acc = Account(profile_id=seed_data["profile"].id, name=name, bank_name="B", account_type=kind, currency="EUR")
    db.add(acc)
    await db.commit()
    await db.refresh(acc)
    return acc


async def _get(client, seed_data, path, **params):
    res = await client.get(f"/api/analytics/{path}", params=params, headers={"X-Profile-Id": str(seed_data["profile"].id)})
    assert res.status_code == 200, res.text
    return res.json()


async def test_a_month_is_worth_the_same_in_every_period(client, db_session, seed_data):
    """Transactions between the last statement and the start of the period used to
    vanish from the count."""
    acc = seed_data["account_courant"]
    db_session.add_all([
        _snap(acc, YEAR_AGO, 100_000),
        _txn(acc, YEAR_AGO + timedelta(days=40), 50_000, 1),   # before the period, after the statement
        _txn(acc, LAST, -10_000, 2),
        _txn(acc, THIS, -5_000, 3),
    ])
    await db_session.commit()

    whole = {p["month"]: p["total"] for p in await _get(client, seed_data, "net-worth")}
    short = {p["month"]: p["total"] for p in await _get(client, seed_data, "net-worth", date_from=str(LAST))}

    assert short == {f"{LAST:%Y-%m}": 140_000, f"{THIS:%Y-%m}": 135_000}   # no point outside the period
    assert all(whole[m] == total for m, total in short.items())
    assert (await _get(client, seed_data, "summary"))["net_worth_cents"] == 135_000


async def test_transactions_after_a_statement_in_its_own_month_count(client, db_session, seed_data):
    acc = seed_data["account_courant"]
    db_session.add_all([_snap(acc, LAST, 100_000), _txn(acc, LAST, -2_000, 1), _txn(acc, LAST_END, -7_000, 2)])
    await db_session.commit()
    series = await _get(client, seed_data, "net-worth")
    assert series[-1]["total"] == 93_000 == (await _get(client, seed_data, "summary"))["net_worth_cents"]


async def test_an_account_with_statements_only_keeps_them_all(client, db_session, seed_data):
    """It used to enter the series at its latest statement, as a jump."""
    acc = await _account(db_session, seed_data, "Livret", AccountType.epargne)
    db_session.add_all([_snap(acc, YEAR_AGO, 200_000), _snap(acc, LAST, 230_000)])
    await db_session.commit()
    series = await _get(client, seed_data, "net-worth")
    assert [(p["month"], p["total"]) for p in series] == [(f"{YEAR_AGO:%Y-%m}", 200_000), (f"{LAST:%Y-%m}", 230_000)]


async def test_a_quiet_period_shows_the_balance_it_opened_with(client, db_session, seed_data):
    acc = seed_data["account_courant"]
    db_session.add(_txn(acc, YEAR_AGO, 40_000, 1))
    await db_session.commit()
    series = await _get(client, seed_data, "net-worth", date_from=str(THIS), date_to=str(TODAY))
    assert [(p["month"], p["total"]) for p in series] == [(f"{THIS:%Y-%m}", 40_000)]


async def test_a_period_ending_mid_month_stops_there(client, db_session, seed_data):
    acc = seed_data["account_courant"]
    db_session.add_all([_txn(acc, LAST, 40_000, 1), _txn(acc, LAST_END, 9_000, 2)])
    await db_session.commit()
    series = await _get(client, seed_data, "net-worth", date_to=str(LAST_END - timedelta(days=1)))
    assert series[-1]["total"] == 40_000


async def test_the_change_counts_the_loan_like_the_amount_does(client, db_session, seed_data):
    acc = seed_data["account_courant"]
    loan = await _account(db_session, seed_data, "Prêt", AccountType.emprunt)
    # No interest, 1 000 a month from the 1st of last month: 9 000 owed at its end, 8 000 now.
    db_session.add_all([
        LoanDetails(account_id=loan.id, principal_cents=1_000_000, interest_rate_pct=0,
                    monthly_payment_cents=100_000, term_months=10, start_date=LAST),
        _txn(acc, LAST, 500_000, 1), _txn(acc, THIS, -100_000, 2),
    ])
    await db_session.commit()

    change = await _get(client, seed_data, "net-worth-change")
    # Paying the instalment moves nothing: −1 000 in the account, −1 000 owed.
    assert change == {"change_cents": 0, "change_percent": 0.0}
    assert (await _get(client, seed_data, "summary"))["net_worth_cents"] == 400_000 - 800_000

    db_session.add(_txn(acc, THIS, 40_000, 3))
    await db_session.commit()
    # −4 000 last month → −3 600: up 10 %, on a negative net worth too.
    assert await _get(client, seed_data, "net-worth-change") == {"change_cents": 40_000, "change_percent": 10.0}


async def test_a_new_account_is_not_a_gain_nor_the_money_moved_into_it_a_loss(client, db_session, seed_data):
    acc = seed_data["account_courant"]
    livret = await _account(db_session, seed_data, "Livret", AccountType.epargne)
    vieux = await _account(db_session, seed_data, "Assurance vie", AccountType.epargne)
    db_session.add_all([
        _txn(acc, LAST, 100_000, 1),
        _txn(acc, THIS, -30_000, 2), _txn(livret, THIS, 30_000, 1),
        _snap(vieux, THIS, 900_000),      # first known this month
    ])
    await db_session.commit()
    assert await _get(client, seed_data, "net-worth-change") == {"change_cents": 0, "change_percent": 0.0}


async def test_no_percentage_without_a_last_month(client, db_session, seed_data):
    assert await _get(client, seed_data, "net-worth-change") == {"change_cents": None, "change_percent": None}


async def test_the_series_stays_in_its_profile(client, db_session, seed_data, extra_profile):
    db_session.add(_txn(seed_data["account_courant"], LAST, 100_000, 1))
    await db_session.commit()
    for path in ("net-worth", "net-worth-change"):
        res = await client.get(f"/api/analytics/{path}", headers={"X-Profile-Id": str(extra_profile.id)})
        assert res.json() in ([], {"change_cents": None, "change_percent": None})
