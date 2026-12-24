import calendar
import re
from typing import List, Literal, Optional
from datetime import date, timedelta
from collections import defaultdict
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from dependencies import current_profile_id
from models import Transaction, Account, Category, BudgetEntry, AccountBalanceSnapshot
from schemas import (
    AnalyticsSummary, CashFlowMonth, CategoryBreakdown, CurrencyBalance,
    RecurringTransaction, RecurringMember, BudgetTableRow, BudgetTableCell,
    BudgetSectionRow, BudgetFullResponse,
    cents_to_display, AnalyticsCurrency, NetWorthChange, PlannedCellEntry,
)
from ownership import require_account, require_category
from services.base_currency import get_base_currency
from services.fx import RateCache
from services.label_groups import LabelGroup, group_by_label

router = APIRouter()


def _month_end(month: str) -> date:
    """Representative conversion date for a ``"YYYY-MM"`` bucket: the last day of
    that month, clamped to today so the current month uses today's rate and no
    future date is ever requested. Historical flows convert at their own period."""
    y, m = int(month[:4]), int(month[5:7])
    last = date(y, m, calendar.monthrange(y, m)[1])
    return min(last, date.today())


def _date_filters(date_from: Optional[date], date_to: Optional[date]):
    filters = []
    if date_from:
        filters.append(Transaction.date >= date_from)
    if date_to:
        filters.append(Transaction.date <= date_to)
    return filters


def _parse_account_ids(account_ids: Optional[str]) -> Optional[List[int]]:
    if not account_ids:
        return None
    try:
        return [int(x.strip()) for x in account_ids.split(",") if x.strip()]
    except ValueError:
        return None


async def _load_account_currencies(db: AsyncSession, parsed_ids: Optional[List[int]], pid: int) -> dict[int, str]:
    q = select(Account.id, Account.currency).where(Account.profile_id == pid)
    if parsed_ids:
        q = q.where(Account.id.in_(parsed_ids))
    rows = await db.execute(q)
    return {r[0]: r[1] or "EUR" for r in rows}


async def scope_currency(db: AsyncSession, pid: int, parsed_ids: Optional[List[int]], forced: Optional[str] = None) -> str:
    """The currency analytics speak in — the budget table's rule: the selected
    accounts' own currency when they all share one (nothing converted), else the
    base currency. `forced` serves the per-account rows of a selection, which
    must stay in the selection's currency to sit side by side."""
    if forced is not None:
        if not re.fullmatch(r"[A-Z]{3}", forced):
            raise HTTPException(status_code=400, detail="Devise inconnue : trois lettres majuscules attendues (EUR, CHF…).")
        return forced
    if parsed_ids:
        currencies = set((await _load_account_currencies(db, parsed_ids, pid)).values())
        if len(currencies) == 1:
            return currencies.pop()
    return await get_base_currency(db, pid)


@router.get("/currency", response_model=AnalyticsCurrency)
async def analytics_currency(
    account_ids: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """The currency the analytics of these accounts are given in (`scope_currency`):
    the interface labels with it and passes it to the per-account rows."""
    return AnalyticsCurrency(currency=await scope_currency(db, pid, _parse_account_ids(account_ids)))


async def _loan_debt_cents(db: AsyncSession, acc: Account, as_of: date) -> Optional[int]:
    """What is still owed on a loan account at a date, from its amortization
    schedule. None: not a loan, or its details are too incomplete to tell."""
    from models import AccountType, LoanDetails, LoanExtraPayment
    from services.loans import compute_amortization

    if acc.account_type != AccountType.emprunt:
        return None
    details = (await db.execute(select(LoanDetails).where(LoanDetails.account_id == acc.id))).scalar_one_or_none()
    if details is None or not details.principal_cents:
        return None
    extras = (await db.execute(select(LoanExtraPayment).where(LoanExtraPayment.account_id == acc.id))).scalars().all()
    amort = compute_amortization(
        principal_cents=details.principal_cents,
        annual_rate_pct=details.interest_rate_pct,
        term_months=details.term_months,
        start_date=details.start_date,
        monthly_payment_cents=details.monthly_payment_cents,
        extra_payments=[(e.date, e.amount_cents) for e in extras],
        as_of=as_of,
    )
    return amort["remaining_cents"] if amort["computable"] else None


@router.get("/summary", response_model=AnalyticsSummary)
async def summary(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,     # forced target currency (per-account rows)
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    acc_ccys = await _load_account_currencies(db, parsed_ids, pid)
    rates = RateCache()  # memoize rate lookups for this request

    filters = _date_filters(date_from, date_to)
    filters.append(Transaction.is_internal_transfer == False)
    filters.append(Transaction.profile_id == pid)
    if parsed_ids:
        filters.append(Transaction.account_id.in_(parsed_ids))

    # Flows convert at each transaction's own period rate (group by month), so
    # historical income/expenses reflect the FX of when they happened.
    txn_rows = (await db.execute(
        select(
            Transaction.account_id,
            Transaction.is_debit,
            func.strftime("%Y-%m", Transaction.date).label("month"),
            func.sum(Transaction.amount_cents).label("total"),
        )
        .where(and_(*filters))
        .group_by(Transaction.account_id, Transaction.is_debit, "month")
    )).all()

    fx_incomplete = False
    total_income = 0
    total_expenses = 0
    for r in txn_rows:
        ccy = acc_ccys.get(r.account_id, "EUR")
        converted, ok = await rates.convert_checked(db, r.total, ccy, base_ccy, _month_end(r.month))
        if not ok:
            fx_incomplete = True
        if r.is_debit:
            total_expenses += converted
        else:
            total_income += converted
    net_cash_flow = total_income - total_expenses

    today = date.today()

    from sqlalchemy.orm import selectinload
    from models import AccountType
    from routers.investments import holdings_value_by_account

    acc_q2 = (
        select(Account)
        .options(selectinload(Account.loan_details))
        .where(Account.profile_id == pid, Account.is_active == True)  # noqa: E712
    )
    if parsed_ids:
        acc_q2 = acc_q2.where(Account.id.in_(parsed_ids))
    all_acc = (await db.execute(acc_q2)).scalars().all()
    # Value every account's holdings in one pass — doing it inside the loop below
    # re-queried and re-enriched holdings once per account.
    holdings_values = await holdings_value_by_account(db, {a.id: (a.currency or "EUR") for a in all_acc})
    net_worth = 0
    total_loans = 0  # outstanding loan debt, in base currency (positive)
    by_ccy: dict[str, dict] = {}  # per native currency: {native_cents, converted_cents}
    for acc in all_acc:
        acc_id = acc.id
        acc_ccy = acc.currency or "EUR"
        is_loan = (
            acc.account_type == AccountType.emprunt
            and acc.loan_details is not None
            and acc.loan_details.principal_cents
        )
        snap_q = await db.execute(
            select(AccountBalanceSnapshot)
            .where(AccountBalanceSnapshot.account_id == acc_id)
            .order_by(AccountBalanceSnapshot.date.desc())
            .limit(1)
        )
        snap = snap_q.scalar_one_or_none()
        if snap:
            t_q = await db.execute(
                select(func.sum(Transaction.amount_cents * func.iif(Transaction.is_debit == False, 1, -1)))
                .where(and_(
                    Transaction.account_id == acc_id,
                    Transaction.date > snap.date,
                    Transaction.is_internal_transfer == False
                ))
            )
            balance = snap.amount_cents + (t_q.scalar() or 0)
        else:
            t_q = await db.execute(
                select(func.sum(Transaction.amount_cents * func.iif(Transaction.is_debit == False, 1, -1)))
                .where(and_(
                    Transaction.account_id == acc_id,
                    Transaction.is_internal_transfer == False
                ))
            )
            balance = t_q.scalar() or 0

        if is_loan:
            # A loan's contribution to net worth is its outstanding debt (negative),
            # derived from the amortization schedule — no manual snapshot needed.
            debt = await _loan_debt_cents(db, acc, today)
            if debt is not None:
                balance = -debt
        else:
            # Holdings-priced investment accounts carry their value in positions,
            # which SUPERSEDES the snapshot/transaction balance (avoids double-count).
            hv = holdings_values.get(acc_id, 0)
            if hv:
                balance = hv
        converted, ok = await rates.convert_checked(db, balance, acc_ccy, base_ccy, today)
        if not ok:
            fx_incomplete = True
        net_worth += converted
        if is_loan and converted < 0:
            total_loans += -converted  # positive outstanding debt
        bucket = by_ccy.setdefault(acc_ccy, {"native_cents": 0, "converted_cents": 0})
        bucket["native_cents"] += balance
        bucket["converted_cents"] += converted

    net_worth_excl_loans = net_worth + total_loans
    net_worth_by_currency = [
        CurrencyBalance(currency=ccy, native_cents=v["native_cents"], converted_cents=v["converted_cents"])
        for ccy, v in sorted(by_ccy.items(), key=lambda kv: kv[1]["converted_cents"], reverse=True)
    ]

    last_date_q = await db.execute(select(func.max(Transaction.date)).where(Transaction.profile_id == pid))
    last_date = last_date_q.scalar()
    last_transaction_date = str(last_date) if last_date else None

    return AnalyticsSummary(
        total_income_cents=total_income,
        total_expenses_cents=total_expenses,
        net_cash_flow_cents=net_cash_flow,
        net_worth_cents=net_worth,
        net_worth_excl_loans_cents=net_worth_excl_loans,
        total_loans_cents=total_loans,
        total_income_display=cents_to_display(total_income, base_ccy),
        total_expenses_display=cents_to_display(total_expenses, base_ccy),
        net_cash_flow_display=cents_to_display(net_cash_flow, base_ccy),
        net_worth_display=cents_to_display(net_worth, base_ccy),
        net_worth_excl_loans_display=cents_to_display(net_worth_excl_loans, base_ccy),
        total_loans_display=cents_to_display(total_loans, base_ccy),
        last_transaction_date=last_transaction_date,
        base_currency=await get_base_currency(db, pid),
        currency=base_ccy,
        net_worth_by_currency=net_worth_by_currency,
        fx_incomplete=fx_incomplete,
    )


@router.get("/by-category", response_model=List[CategoryBreakdown])
async def by_category(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,     # forced target currency (per-account rows)
    income: bool = False,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    acc_ccys = await _load_account_currencies(db, parsed_ids, pid)
    rates = RateCache()  # memoize rate lookups for this request

    filters = _date_filters(date_from, date_to)
    filters.append(Transaction.is_debit == (not income))
    filters.append(Transaction.is_internal_transfer == False)
    filters.append(Transaction.profile_id == pid)
    if parsed_ids:
        filters.append(Transaction.account_id.in_(parsed_ids))

    txn_rows = (await db.execute(
        select(
            Transaction.category_id,
            Transaction.account_id,
            func.strftime("%Y-%m", Transaction.date).label("month"),
            func.sum(Transaction.amount_cents).label("total"),
            func.count(Transaction.id).label("cnt"),
        )
        .where(and_(*filters))
        .group_by(Transaction.category_id, Transaction.account_id, "month")
    )).all()

    cat_totals: dict[int | None, int] = defaultdict(int)
    cat_counts: dict[int | None, int] = defaultdict(int)
    for r in txn_rows:
        ccy = acc_ccys.get(r.account_id, "EUR")
        converted = await rates.convert(db, r.total, ccy, base_ccy, _month_end(r.month))
        cat_totals[r.category_id] += converted
        cat_counts[r.category_id] += r.cnt

    grand_total = sum(cat_totals.values()) or 1

    cat_ids = [cid for cid in cat_totals if cid is not None]
    cat_name: dict = {}
    cat_parent: dict = {}
    if cat_ids:
        cats = await db.execute(select(Category).where(Category.id.in_(cat_ids)))
        for c in cats.scalars():
            cat_name[c.id] = c.name
            cat_parent[c.id] = c.parent_id

    result = []
    for cat_id in sorted(cat_totals, key=lambda x: cat_totals[x], reverse=True):
        result.append(CategoryBreakdown(
            category_id=cat_id,
            category_name=cat_name.get(cat_id, "Non catégorisé") if cat_id else "Non catégorisé",
            parent_id=cat_parent.get(cat_id),
            total_cents=cat_totals[cat_id],
            count=cat_counts[cat_id],
            percentage=round(cat_totals[cat_id] / grand_total * 100, 1),
        ))
    return result


@router.get("/spending-trends")
async def spending_trends(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,     # forced target currency (per-account rows)
    income: bool = False,
    granularity: Literal["month", "day"] = "month",
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Per-category totals over time, one `{period, amount_cents}` point per bucket.

    `period` is `YYYY-MM`, or `YYYY-MM-DD` with `granularity=day` — for a short
    range, where one bar per month says nothing about when the money went. Every
    bucket is converted at the end of ITS month (a transaction's period, never
    today's rate), and with `day` every day of the requested range is returned,
    empty ones included, so the bars are evenly spaced."""
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    acc_ccys = await _load_account_currencies(db, parsed_ids, pid)
    rates = RateCache()  # memoize rate lookups for this request

    filters = _date_filters(date_from, date_to)
    filters.append(Transaction.is_debit == (not income))
    filters.append(Transaction.is_internal_transfer == False)
    filters.append(Transaction.profile_id == pid)
    if parsed_ids:
        filters.append(Transaction.account_id.in_(parsed_ids))

    bucket = "%Y-%m-%d" if granularity == "day" else "%Y-%m"
    txn_rows = (await db.execute(
        select(
            Transaction.category_id,
            Transaction.account_id,
            func.strftime(bucket, Transaction.date).label("period"),
            func.sum(Transaction.amount_cents).label("total"),
        )
        .where(and_(*filters))
        .group_by(Transaction.category_id, Transaction.account_id, "period")
    )).all()

    data: dict = defaultdict(lambda: defaultdict(int))
    periods: set = set()
    cat_ids_set: set = set()
    for r in txn_rows:
        ccy = acc_ccys.get(r.account_id, "EUR")
        converted = await rates.convert(db, r.total, ccy, base_ccy, _month_end(r.period[:7]))
        data[r.category_id][r.period] += converted
        periods.add(r.period)
        if r.category_id is not None:
            cat_ids_set.add(r.category_id)

    if granularity == "day" and date_from and date_to and data:
        last = min(date_to, date.today())
        periods.update((date_from + timedelta(days=n)).isoformat() for n in range((last - date_from).days + 1))

    cat_map: dict = {}
    cat_colors: dict = {}
    cat_account: dict = {}
    if cat_ids_set:
        cats = await db.execute(select(Category).where(Category.id.in_(list(cat_ids_set))))
        for c in cats.scalars():
            cat_map[c.id] = c.name
            cat_colors[c.id] = c.color
            cat_account[c.id] = c.account_id

    sorted_periods = sorted(periods)

    def series(cat_id) -> list:
        return [{"period": p, "amount_cents": data[cat_id].get(p, 0)} for p in sorted_periods]

    result = []
    for cat_id in sorted(cat_ids_set, key=lambda x: cat_map.get(x, "")):
        result.append({
            "category_id": cat_id,
            "category_name": cat_map.get(cat_id, "Non catégorisé"),
            "category_color": cat_colors.get(cat_id, "#94a3b8"),
            "category_account_id": cat_account.get(cat_id),
            "series": series(cat_id),
        })

    if None in data:
        result.append({
            "category_id": None,
            "category_name": "Non catégorisé",
            "category_color": "#94a3b8",
            "category_account_id": None,
            "series": series(None),
        })

    return result


@router.get("/cash-flow", response_model=List[CashFlowMonth])
async def cash_flow(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,     # forced target currency (per-account rows)
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    acc_ccys = await _load_account_currencies(db, parsed_ids, pid)
    rates = RateCache()  # memoize rate lookups for this request

    filters = _date_filters(date_from, date_to)
    filters.append(Transaction.is_internal_transfer == False)
    filters.append(Transaction.profile_id == pid)
    if parsed_ids:
        filters.append(Transaction.account_id.in_(parsed_ids))
    base = and_(*filters)

    txn_rows = (await db.execute(
        select(
            func.strftime("%Y-%m", Transaction.date).label("month"),
            Transaction.account_id,
            Transaction.is_debit,
            func.sum(Transaction.amount_cents).label("total"),
        )
        .where(base)
        .group_by("month", Transaction.account_id, Transaction.is_debit)
    )).all()

    monthly: dict = defaultdict(lambda: {"income": 0, "expenses": 0})
    for r in txn_rows:
        ccy = acc_ccys.get(r.account_id, "EUR")
        converted = await rates.convert(db, r.total, ccy, base_ccy, _month_end(r.month))
        if r.is_debit:
            monthly[r.month]["expenses"] += converted
        else:
            monthly[r.month]["income"] += converted

    return [
        CashFlowMonth(
            month=m,
            income_cents=v["income"],
            expenses_cents=v["expenses"],
            net_cents=v["income"] - v["expenses"],
        )
        for m, v in sorted(monthly.items())
    ]


async def _balances_by_month(
    db: AsyncSession, pid: int, parsed_ids: Optional[List[int]],
    date_from: Optional[date], date_to: Optional[date],
) -> tuple[dict[int, Account], dict[str, dict[int, int]], dict[int, int]]:
    """Each active account's balance at the end of the months where it is known,
    in its own currency: ``{"YYYY-MM": {account_id: cents}}`` — and, for an account
    with transactions, what it held before the first one.

    A month's balance never depends on the period asked for: it is worked out from
    ALL the account's transactions, `date_to` only stopping the count (a period
    ending mid-month). `date_from` is not a filter here — starting the count at the
    period lost everything between the last statement and it — it only says how far
    back the holdings' history is wanted."""
    acc_q = select(Account).where(Account.profile_id == pid, Account.is_active == True)  # noqa: E712
    if parsed_ids:
        acc_q = acc_q.where(Account.id.in_(parsed_ids))
    acc_map = {a.id: a for a in (await db.execute(acc_q)).scalars()}

    days: dict[int, list] = defaultdict(list)
    for r in await db.execute(
        select(
            Transaction.account_id,
            Transaction.date,
            func.sum(Transaction.amount_cents * func.iif(Transaction.is_debit == False, 1, -1)).label("net"),  # noqa: E712
        )
        .where(Transaction.profile_id == pid)
        .group_by(Transaction.account_id, Transaction.date)
        .order_by(Transaction.date)
    ):
        if r.account_id in acc_map:
            days[r.account_id].append((r.date, r.net))

    statements: dict[int, list] = defaultdict(list)
    for snap in (await db.execute(
        select(AccountBalanceSnapshot)
        .where(AccountBalanceSnapshot.profile_id == pid)
        .order_by(AccountBalanceSnapshot.date, AccountBalanceSnapshot.id)
    )).scalars():
        if snap.account_id in acc_map:
            statements[snap.account_id].append(snap)

    def counted(d: date) -> bool:
        return date_to is None or d <= date_to

    monthly: dict[str, dict[int, int]] = defaultdict(dict)
    opening: dict[int, int] = {}
    for acc_id in acc_map:
        moves, snaps = days.get(acc_id), statements.get(acc_id, [])
        if not moves:
            # Statements only: each one is a known balance.
            for snap in snaps:
                if counted(snap.date):
                    monthly[snap.date.strftime("%Y-%m")][acc_id] = snap.amount_cents
            continue
        # Anchored on the latest statement: what the account held before its first transaction.
        balance = 0
        if snaps:
            last = snaps[-1]
            balance = last.amount_cents - sum(net for d, net in moves if d <= last.date)
            if counted(last.date):
                monthly[last.date.strftime("%Y-%m")][acc_id] = last.amount_cents
        opening[acc_id] = balance
        for d, net in moves:
            if counted(d):
                balance += net
                monthly[d.strftime("%Y-%m")][acc_id] = balance

    # Holdings-priced investment accounts have no transactions/snapshots — inject
    # their reconstructed month-end value (clamped to the requested window) so they
    # count toward net worth, matching the Investissements page.
    from routers.investments import _holdings_monthly_values, account_holdings_value_cents
    from models import AccountType
    today_month = date.today().strftime("%Y-%m")
    known = sorted(monthly)
    lo = min([m for m in (known[0] if known else None, date_from.strftime("%Y-%m") if date_from else None) if m], default=None)
    hi = date_to.strftime("%Y-%m") if date_to else (known[-1] if known else None)
    # The current month within the window gets the live holdings value (includes
    # locked / no-history positions); earlier months use historical reconstruction.
    current_month = today_month if (not hi or today_month <= hi) and (not lo or today_month >= lo) else None
    for acc in acc_map.values():
        if acc.account_type != AccountType.investissement:
            continue
        for entry in await _holdings_monthly_values(db, acc.id, acc.currency or "EUR"):
            m = entry["month"]
            if (lo and m < lo) or (hi and m > hi) or m == current_month:
                continue
            monthly[m][acc.id] = entry["amount_cents"]
        if current_month:
            live = await account_holdings_value_cents(db, acc.id, acc.currency or "EUR")
            if live:
                monthly[current_month][acc.id] = live
    return acc_map, monthly, opening


@router.get("/net-worth")
async def net_worth_history(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,     # forced target currency (per-account rows)
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    rates = RateCache()  # memoize rate lookups for this request
    acc_map, monthly, _ = await _balances_by_month(db, pid, parsed_ids, date_from, date_to)

    async def point(month: str, balances: dict[int, int]) -> dict:
        entry = {"month": month, "total": 0}
        for acc_id, balance in balances.items():
            acc = acc_map[acc_id]
            converted = await rates.convert(db, balance, acc.currency or "EUR", base_ccy, _month_end(month))
            entry[acc.name] = converted
            entry[f"{acc.name}_native"] = balance
            entry["total"] += converted
        return entry

    first = date_from.strftime("%Y-%m") if date_from else None
    result = []
    last_known: dict[int, int] = {}
    for month in sorted(monthly):
        # Carry each account's last-known balance forward so it persists in months
        # where it has no new data (otherwise a holdings/snapshot account would drop
        # out of the total on months without a transaction) — including into the
        # period from the months before it.
        last_known.update(monthly[month])
        if first is None or month >= first:
            result.append(await point(month, last_known))
    if not result and last_known:
        # Nothing moved during the period: the balances it opened with still stand.
        month = min(date_to or date.today(), date.today()).strftime("%Y-%m")
        if first is None or month >= first:
            result.append(await point(month, last_known))
    return result


@router.get("/net-worth-change", response_model=NetWorthChange)
async def net_worth_change(
    account_ids: Optional[str] = None,
    currency: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """How the summary's `net_worth_cents` moved since the end of last month: same
    measure (loans deducted), as of today whatever the period on screen.

    Its own endpoint because it may wait for the holdings' price history, which the
    summary must not. An account whose balance was not known last month is left
    out: entering the series is not a gain."""
    from models import AccountType
    parsed_ids = _parse_account_ids(account_ids)
    base_ccy = await scope_currency(db, pid, parsed_ids, currency)
    rates = RateCache()
    today = date.today()
    this_month, last_month_end = today.strftime("%Y-%m"), today.replace(day=1) - timedelta(days=1)
    acc_map, monthly, opening = await _balances_by_month(db, pid, parsed_ids, None, today)

    # An account whose first transaction is this month held its opening balance until
    # then (the money moved into it left another one). Not an investment account: its
    # positions, not its transactions, make its value.
    before = {i: b for i, b in opening.items() if acc_map[i].account_type != AccountType.investissement}
    now = dict(before)
    for month in sorted(monthly):
        now.update(monthly[month])
        if month < this_month:
            before.update(monthly[month])
    for acc in acc_map.values():
        debt_now = await _loan_debt_cents(db, acc, today)
        if debt_now is not None:   # supersedes any statement, as in the summary
            now[acc.id] = -debt_now
            before[acc.id] = -await _loan_debt_cents(db, acc, last_month_end)

    if not before:
        return NetWorthChange(change_cents=None, change_percent=None)
    previous = current = 0
    for acc_id, balance in before.items():
        ccy = acc_map[acc_id].currency or "EUR"
        previous += await rates.convert(db, balance, ccy, base_ccy, last_month_end)
        current += await rates.convert(db, now[acc_id], ccy, base_ccy, today)
    change = current - previous
    return NetWorthChange(
        change_cents=change,
        change_percent=round(change / abs(previous) * 100, 1) if previous else None,
    )


def _as_recurring(group: LabelGroup) -> RecurringTransaction:
    return RecurringTransaction(
        description=group.keyword,
        rule_pattern=group.pattern,
        occurrences=group.count,
        avg_amount_cents=int(group.total_cents / group.count),
        currency=group.currency,
        last_date=group.last_date,
        category_id=group.top_category_id,
        transactions=[
            RecurringMember(id=m.id, date=m.date, description=m.description, amount_cents=m.amount_cents,
                            account_id=m.account_id, category_id=m.category_id)
            for m in sorted(group.members, key=lambda m: (m.date, m.id), reverse=True)
        ],
    )


# Columns the recurring endpoints need: the group itself, plus what a rule can
# test (account, direction, currency) so coverage is checked on real rows.
_RECURRING_COLS = (
    Transaction.id, Transaction.description, Transaction.amount_cents, Transaction.date, Transaction.category_id,
    Transaction.account_id, Transaction.is_debit, Transaction.currency,
)
# Real rows tested per group when deciding whether rules cover it.
_COVERAGE_SAMPLE = 5


@router.get("/recurring", response_model=List[RecurringTransaction])
async def recurring(
    account_ids: Optional[str] = None,
    income: bool = False,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Recurring expenses, or recurring income with `income=true`. One direction
    at a time: a purchase and its refund share a label, and averaging the two
    describes neither."""
    parsed_ids = _parse_account_ids(account_ids)
    rec_filters = [
        Transaction.is_internal_transfer == False,  # noqa: E712
        Transaction.is_debit == (not income),
        Transaction.profile_id == pid,
    ]
    if parsed_ids:
        rec_filters.append(Transaction.account_id.in_(parsed_ids))
    raw = (await db.execute(select(*_RECURRING_COLS).where(and_(*rec_filters)))).all()
    return [_as_recurring(g) for g in group_by_label(raw, min_count=2)[:50]]


def _coverage_sample(members) -> list:
    """The most recent real rows of a group, one per distinct (label, account)."""
    seen: set = set()
    sample = []
    for m in sorted(members, key=lambda m: m.date, reverse=True):
        sig = (m.description, m.account_id)
        if sig in seen:
            continue
        seen.add(sig)
        sample.append({
            "description": m.description, "amount_cents": m.amount_cents, "date": str(m.date),
            "is_debit": m.is_debit, "currency": m.currency or "", "account_id": m.account_id,
        })
        if len(sample) >= _COVERAGE_SAMPLE:
            break
    return sample


@router.get("/recurring-uncovered", response_model=List[RecurringTransaction])
async def recurring_uncovered(
    account_ids: Optional[str] = None,
    income: bool = False,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Recurring expenses (income with `income=true`) that no active rule matches
    — good candidates for creating a new categorization rule.

    Coverage is tested on the group's REAL transactions (their own label,
    account, amount), never on the cleaned-up keyword: a rule can match the
    keyword while matching no actual row, and the group would then vanish from
    this list although nothing classifies it."""
    from models import CategoryRule
    from services.categorizer import rule_matches

    parsed_ids = _parse_account_ids(account_ids)
    rec_filters = [
        Transaction.is_internal_transfer == False,  # noqa: E712
        Transaction.is_debit == (not income),
        Transaction.profile_id == pid,
    ]
    if parsed_ids:
        rec_filters.append(Transaction.account_id.in_(parsed_ids))
    raw = (await db.execute(select(*_RECURRING_COLS).where(and_(*rec_filters)))).all()

    rules = (await db.execute(
        select(CategoryRule).where(CategoryRule.is_active == True, CategoryRule.profile_id == pid)  # noqa: E712
    )).scalars().all()

    out = []
    for group in group_by_label(raw, min_count=2):
        covered = all(
            any(rule_matches(rule, txn) for rule in rules)
            for txn in _coverage_sample(group.members)
        )
        if not covered:
            out.append(_as_recurring(group))
        if len(out) >= 50:
            break
    return out


@router.put("/budget")
async def upsert_budget_entry(
    category_id: int,
    month: str,
    expected_amount_cents: int,
    account_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    await require_category(db, pid, category_id)
    await require_account(db, pid, account_id)
    base = [
        BudgetEntry.category_id == category_id,
        BudgetEntry.month == month,
        BudgetEntry.profile_id == pid,
    ]
    scope = base + [
        BudgetEntry.account_id == account_id if account_id is not None else BudgetEntry.account_id.is_(None)
    ]
    # Use .all() (not scalar_one_or_none) so legacy duplicate rows don't 500.
    entries = (await db.execute(select(BudgetEntry).where(and_(*scope)))).scalars().all()

    if expected_amount_cents == 0:
        # Clearing the adjustment. From the aggregate ("Tous") view also remove any
        # account-specific adjustments for this cat/month, so an adjustment made in
        # a per-account view can always be cleared here.
        to_delete = list(entries)
        if account_id is None:
            to_delete += (await db.execute(
                select(BudgetEntry).where(and_(*base, BudgetEntry.account_id.isnot(None)))
            )).scalars().all()
        for e in to_delete:
            await db.delete(e)
    elif entries:
        entries[0].expected_amount_cents = expected_amount_cents
        for extra in entries[1:]:  # collapse any legacy duplicates
            await db.delete(extra)
    else:
        db.add(BudgetEntry(
            category_id=category_id, month=month,
            expected_amount_cents=expected_amount_cents, account_id=account_id, profile_id=pid,
        ))
    await db.commit()
    return {"ok": True}


@router.get("/budget-full", response_model=BudgetFullResponse)
async def budget_full(
    year: int = Query(default=None),
    account_id: Optional[int] = Query(default=None),
    account_ids: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    from datetime import date as date_type

    if year is None:
        year = date_type.today().year

    month_list = [f"{year:04d}-{m:02d}" for m in range(1, 13)]

    date_from = f"{year:04d}-01-01"
    date_to = f"{year:04d}-12-31"

    txn_filters = [
        Transaction.date >= date_from,
        Transaction.date <= date_to,
        Transaction.is_internal_transfer == False,
        Transaction.profile_id == pid,
    ]
    parsed_acc_ids = _parse_account_ids(account_ids)
    if account_id is not None:
        txn_filters.append(Transaction.account_id == account_id)
    elif parsed_acc_ids:
        txn_filters.append(Transaction.account_id.in_(parsed_acc_ids))

    # One account reads in its own currency, untouched. Several accounts only add
    # up once they are in ONE currency: the one they all share, else the base
    # currency — each (account, month) bucket converted at that month's rate, like
    # every other flow. Adding raw cents made 100 CHF + 100 € read as "200 €".
    acc_ccys = await _load_account_currencies(db, None, pid)
    if account_id is not None:
        scope_ccys = {acc_ccys.get(account_id, "EUR")}
    else:
        scope_ccys = {ccy for aid, ccy in acc_ccys.items() if not parsed_acc_ids or aid in parsed_acc_ids}
    currency = next(iter(scope_ccys)) if len(scope_ccys) == 1 else await get_base_currency(db, pid)
    rates = RateCache()
    fx_incomplete = False

    async def in_table_currency(cents: int, from_account: Optional[int], month: str) -> int:
        """An amount of `from_account` (None: typed in the all-accounts view, so
        already in the table's currency) as the table shows it."""
        nonlocal fx_incomplete
        ccy = currency if from_account is None else acc_ccys.get(from_account, currency)
        if ccy == currency:
            return cents
        converted, ok = await rates.convert_checked(db, cents, ccy, currency, _month_end(month))
        if not ok:
            fx_incomplete = True
        return converted

    rows = await db.execute(
        select(
            func.strftime("%Y-%m", Transaction.date).label("month"),
            Transaction.account_id,
            Transaction.category_id,
            Transaction.is_debit,
            func.sum(Transaction.amount_cents).label("total"),
        )
        .where(and_(*txn_filters))
        .group_by("month", Transaction.account_id, Transaction.category_id, Transaction.is_debit)
    )
    actuals: dict = defaultdict(lambda: defaultdict(int))
    # The same, account by account: a planned expense is judged against its OWN account.
    actuals_by_account: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for r in rows:
        converted = await in_table_currency(r.total, r.account_id, r.month)
        actuals[r.category_id][r.month] += converted
        actuals_by_account[r.category_id][r.month][r.account_id] += converted

    budget_filters = [BudgetEntry.month.in_(month_list), BudgetEntry.profile_id == pid]
    if account_id is not None:
        budget_filters.append(BudgetEntry.account_id == account_id)
    elif parsed_acc_ids:
        budget_filters.append(BudgetEntry.account_id.in_(parsed_acc_ids) | (BudgetEntry.account_id == None))
    else:
        budget_filters.append(BudgetEntry.account_id == None)

    budget_rows = await db.execute(
        select(BudgetEntry).where(and_(*budget_filters))
    )
    budgets: dict = defaultdict(lambda: defaultdict(int))
    for b in budget_rows.scalars():
        budgets[b.category_id][b.month] = await in_table_currency(b.expected_amount_cents, b.account_id, b.month)

    # Planned expenses (forecast layer) — same account scoping as budgets.
    from models import PlannedExpense
    planned_filters = [PlannedExpense.month.in_(month_list), PlannedExpense.profile_id == pid]
    if account_id is not None:
        planned_filters.append(PlannedExpense.account_id == account_id)
    elif parsed_acc_ids:
        planned_filters.append(PlannedExpense.account_id.in_(parsed_acc_ids) | (PlannedExpense.account_id == None))
    else:
        planned_filters.append(PlannedExpense.account_id == None)
    planned_rows = await db.execute(select(PlannedExpense).where(and_(*planned_filters)).order_by(PlannedExpense.id))
    # Every entry of a cell — in « Tous » there can be one per account, plus one
    # typed in « Tous » itself. Keeping only the last one hid the others.
    planned: dict = defaultdict(lambda: defaultdict(list))
    for p in planned_rows.scalars():
        planned[p.category_id][p.month].append((p, await in_table_currency(p.amount_cents, p.account_id, p.month)))

    def planned_cell(category_id: int, month: str) -> dict:
        """The planned layer of one cell, decided entry by entry — here, not in
        the browser, which only sees the cell's total. An entry is compared with
        the transactions of ITS account (all of them for one typed in « Tous »):
        in « Tous », another account's purchase used to offer to "confirm" it,
        which hid it from its own account's table while the budget plan still
        counted it.
          - confirmed by the user, or met by a transaction of the same amount: done;
          - no transaction yet: still a forecast (`planned_active_cents`);
          - a transaction of another amount: to confirm."""
        entries = planned[category_id].get(month, [])
        active = 0
        states = set()
        listed = []
        for p, amount in entries:
            own = actuals[category_id].get(month, 0) if p.account_id is None \
                else actuals_by_account[category_id][month].get(p.account_id, 0)
            if p.matched or own == amount:
                state = "done"
            elif own == 0:
                active += amount
                state = "planned"
            else:
                state = "confirm"
            if state != "done":
                states.add(state)
            listed.append(PlannedCellEntry(id=p.id, account_id=p.account_id, amount_cents=amount, state=state))
        return dict(
            planned_cents=sum(amount for _, amount in entries),
            planned_matched=bool(entries) and all(p.matched for p, _ in entries),
            planned_id=entries[0][0].id if len(entries) == 1 else None,
            planned_count=len(entries),
            planned_state="confirm" if "confirm" in states else "planned" if states else "none",
            planned_active_cents=active,
            planned_entries=listed,
        )

    cats_result = await db.execute(select(Category).where(Category.profile_id == pid))
    all_cats = list(cats_result.scalars())

    income_cats = []
    fixed_cats = []
    variable_cats = []
    for cat in all_cats:
        if account_id is not None and cat.account_id is not None and cat.account_id != account_id:
            continue
        # Archived categories are hidden from the budget unless they still carry data
        # in the shown range (keeps historical totals correct, drops dead rows).
        if getattr(cat, "archived", False) and not (
            actuals.get(cat.id) or budgets.get(cat.id) or planned.get(cat.id)
        ):
            continue
        if cat.is_income:
            income_cats.append(cat)
        elif getattr(cat, "expense_type", None) == "fixed":
            fixed_cats.append(cat)
        else:
            variable_cats.append(cat)

    income_cats.sort(key=lambda c: c.name)
    fixed_cats.sort(key=lambda c: c.name)
    variable_cats.sort(key=lambda c: c.name)

    def build_section(cats_list, section_key, section_label):
        rows_out = []
        section_totals_actual = {m: 0 for m in month_list}
        section_totals_expected = {m: 0 for m in month_list}
        # Sum of planned expenses that are still "active" (no transaction yet), so
        # totals/RESTE/SOLDE NET reflect the forecast — mirrors cellDisplayValue.
        section_totals_planned = {m: 0 for m in month_list}
        total_actual_all = 0
        total_expected_all = 0

        for cat in cats_list:
            cells = []
            row_total_actual = 0
            row_total_expected = 0
            for month in month_list:
                actual = actuals[cat.id].get(month, 0)
                expected = budgets[cat.id].get(month, 0)
                layer = planned_cell(cat.id, month)
                cells.append(BudgetTableCell(month=month, actual_cents=actual, expected_cents=expected, **layer))
                section_totals_actual[month] += actual
                section_totals_expected[month] += expected
                section_totals_planned[month] += layer["planned_active_cents"]
                row_total_actual += actual
                row_total_expected += expected
            rows_out.append(BudgetTableRow(
                category_id=cat.id,
                category_name=cat.name,
                category_color=cat.color,
                parent_id=getattr(cat, 'parent_id', None),
                is_investment=getattr(cat, 'is_investment', False) or False,
                cells=cells,
                total_actual_cents=row_total_actual,
                total_expected_cents=row_total_expected,
            ))
            total_actual_all += row_total_actual
            total_expected_all += row_total_expected

        # Fold active planned into expected so cellDisplayValue includes it in totals.
        totals_cells = [
            BudgetTableCell(
                month=m,
                actual_cents=section_totals_actual[m],
                expected_cents=section_totals_expected[m] + section_totals_planned[m],
            )
            for m in month_list
        ]
        totals_row = BudgetTableRow(
            category_id=None,
            category_name=f"TOTAL {section_label}",
            category_color="",
            cells=totals_cells,
            total_actual_cents=total_actual_all,
            total_expected_cents=total_expected_all,
        )

        return BudgetSectionRow(
            section=section_key,
            section_label=section_label,
            rows=rows_out,
            section_totals=totals_row,
        ), section_totals_actual, section_totals_expected, section_totals_planned, total_actual_all, total_expected_all

    sec_revenus, rev_actual, rev_expected, rev_planned, rev_tot_a, rev_tot_e = build_section(income_cats, "revenus", "REVENUS")
    sec_fixes, fix_actual, fix_expected, fix_planned, fix_tot_a, fix_tot_e = build_section(fixed_cats, "depenses_fixes", "DÉPENSES FIXES")
    sec_var, var_actual, var_expected, var_planned, var_tot_a, var_tot_e = build_section(variable_cats, "depenses_variables", "DÉPENSES VARIABLES")

    reste_cells = [
        BudgetTableCell(
            month=m,
            actual_cents=rev_actual[m] - fix_actual[m],
            expected_cents=(rev_expected[m] - fix_expected[m]) + (rev_planned[m] - fix_planned[m]),
        )
        for m in month_list
    ]
    reste_row = BudgetTableRow(
        category_id=None,
        category_name="RESTE APRÈS DÉPENSES FIXES",
        category_color="",
        cells=reste_cells,
        total_actual_cents=rev_tot_a - fix_tot_a,
        total_expected_cents=rev_tot_e - fix_tot_e,
    )

    grand_cells = [
        BudgetTableCell(
            month=m,
            actual_cents=rev_actual[m] - fix_actual[m] - var_actual[m],
            expected_cents=(rev_expected[m] - fix_expected[m] - var_expected[m])
            + (rev_planned[m] - fix_planned[m] - var_planned[m]),
        )
        for m in month_list
    ]
    grand_total_row = BudgetTableRow(
        category_id=None,
        category_name="SOLDE TOTAL",
        category_color="",
        cells=grand_cells,
        total_actual_cents=rev_tot_a - fix_tot_a - var_tot_a,
        total_expected_cents=rev_tot_e - fix_tot_e - var_tot_e,
    )

    return BudgetFullResponse(
        months=month_list,
        sections=[sec_revenus, sec_fixes, sec_var],
        reste_row=reste_row,
        grand_total_row=grand_total_row,
        account_id=account_id,
        currency=currency,
        fx_incomplete=fx_incomplete,
    )
