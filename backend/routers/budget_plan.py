"""The monthly budget plan of one account: envelopes, what they realised, how
they evolve, and the unusual expenses worth asking about.

All the arithmetic is in `services/budget_plan.py`; this file loads, checks and
shapes. Everything is scoped to the active profile AND to one account."""
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import current_profile_id
from models import (
    Account, AccountType, BudgetEnvelope, BudgetEnvelopeAmount, BudgetEnvelopeCategory, BudgetEnvelopeLine, BudgetPlanNote,
)
from schemas import (
    BudgetEvolutionOut, BudgetPlanIn, BudgetPlanOut, CategoryStatsOut, EnvelopeAmountIn, EnvelopeCategoryOut, EnvelopeIn,
    EnvelopeLineOut, EnvelopeOut, EvolutionCell, EvolutionRow, PlannedEntryOut, UnplannedSuggestion,
)
from services import budget_plan as bp

router = APIRouter()

_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
NOTE_MAX = 5000
LINE_NAME_MAX = 80


async def _account(db: AsyncSession, pid: int, account_id: int) -> Account:
    account = (await db.execute(
        select(Account).where(Account.id == account_id, Account.profile_id == pid)
    )).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=404, detail="Compte introuvable")
    if account.account_type != AccountType.courant:
        raise HTTPException(status_code=400, detail="Le plan de budget se fait sur un compte courant.")
    return account


def _month(month: Optional[str]) -> str:
    if month is None:
        return bp.current_month()
    if not _MONTH.match(month):
        raise HTTPException(status_code=422, detail="Mois attendu au format AAAA-MM.")
    return month


def _category_out(e: bp.Envelope, category_id: int, sums: bp.AccountSums, month: str, past: list[str]) -> EnvelopeCategoryOut:
    usual, average, last = bp.category_stats(category_id, sums, past)
    return EnvelopeCategoryOut(
        category_id=category_id, amount_cents=e.category_amounts.get(category_id),
        planned_cents=sums.planned[category_id].get(month, 0),
        realised_cents=sums.by_category[category_id].get(month, 0),
        typical_cents=usual, average_cents=average, last_month_cents=last,
    )


def _envelope_out(e: bp.Envelope, sums: bp.AccountSums, month: str, past: list[str]) -> EnvelopeOut:
    in_force = e.in_force(month)
    # Outside the plan's months it is no target, but still the amount saved then:
    # the editor starts from the current month's, and saving compares with it.
    # Before a start month still to come every amount read 0, and saving the
    # editor's figures unchanged wrote those 0s.
    amount = in_force if in_force is not None else (bp.amount_in_force(e.amounts, month) or 0)
    usual, average, last = bp.history_stats(e, sums, past)
    members = set(e.category_ids)
    out = EnvelopeOut(
        id=e.id, name=e.name, kind=e.kind, category_ids=e.category_ids,
        amount_cents=amount, in_force=in_force is not None, detailed=e.detailed,
        categories=[_category_out(e, c, sums, month, past) for c in e.category_ids],
        lines=[EnvelopeLineOut(id=i, name=name, amount_cents=cents) for i, name, cents in e.lines],
        note=e.note,
        planned_cents=e.planned(sums, month),
        planned=[PlannedEntryOut(id=i, category_id=c, amount_cents=cents)
                 for i, c, m, cents in sums.planned_entries if m == month and c in members],
        realised_cents=e.realised(sums, month),
        typical_cents=usual, average_cents=average, last_month_cents=last,
    )
    if e.kind == bp.UNPLANNED:
        out.ytd_provision_cents, out.ytd_realised_cents = bp.provision_year_to_date(e, sums, month)
    return out


async def _plan_out(db: AsyncSession, pid: int, account: Account, month: str,
                    envelopes: list[bp.Envelope], exists: bool, note: Optional[str] = None,
                    start_month: Optional[str] = None) -> BudgetPlanOut:
    """One month of a plan — the saved one, or a proposal that is not saved."""
    categories = await bp.profile_categories(db, pid)
    first_month = await bp.first_month_of(db, pid, account.id)
    # A typical month is read from full months that happened: for a month still
    # to come, the twelve before today, not months of zeros.
    past = bp.history_months(min(month, bp.current_month()), first_month)
    # Far enough back for a typical month AND for the provision since January.
    first = min([*past, f"{month[:4]}-01", month])
    sums = await bp.load_sums(db, pid, account.id, first, month)
    income_ids = {cid for cid, c in categories.items() if c.is_income}
    out = bp.outside(sums, envelopes, income_ids, month)
    return BudgetPlanOut(
        account_id=account.id, currency=account.currency or "EUR", month=month, exists=exists, note=note,
        start_month=start_month, first_month=first_month,
        envelopes=[_envelope_out(e, sums, month, past) for e in envelopes],
        outside_spent_cents=out.spent, outside_received_cents=out.received, outside_category_ids=out.category_ids,
        unplanned_cents=sums.unplanned.get(month, 0),
    )


@router.get("", response_model=BudgetPlanOut)
async def get_plan(
    account_id: int,
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """The account's plan read against one month (the current one by default)."""
    account = await _account(db, pid, account_id)
    envelopes = await bp.load_envelopes(db, pid, account.id)
    return await _plan_out(db, pid, account, _month(month), envelopes, exists=bool(envelopes),
                           note=await bp.load_plan_note(db, pid, account.id),
                           start_month=await bp.load_plan_start(db, pid, account.id))


@router.get("/proposal", response_model=BudgetPlanOut)
async def get_proposal(
    account_id: int,
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """A first split to start from, with amounts read from the account's
    history. Nothing is saved: the editor shows it, the user changes it."""
    account = await _account(db, pid, account_id)
    month = _month(month)
    categories = await bp.profile_categories(db, pid)
    past = bp.history_months(month, await bp.first_month_of(db, pid, account.id))
    sums = await bp.load_sums(db, pid, account.id, min([*past, month]), month)
    unusual = await bp.unusual_expenses(db, pid, account.id, month, bp.HISTORY_MONTHS + 1, categories)
    envelopes = bp.propose(categories, account.id, sums, past, month, unusual)
    return await _plan_out(db, pid, account, month, envelopes, exists=False)


@router.get("/category-stats", response_model=List[CategoryStatsOut])
async def get_category_stats(
    account_id: int,
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """What each category the account's plan may hold did over the last twelve
    full months — in an envelope or not: it is what the editor's sheet shows
    next to the amount being typed."""
    account = await _account(db, pid, account_id)
    month = _month(month)
    categories = bp.eligible_categories(await bp.profile_categories(db, pid), account.id)
    past = bp.history_months(month, await bp.first_month_of(db, pid, account.id))
    sums = await bp.load_sums(db, pid, account.id, min([*past, month]), month)
    out = []
    for category_id in sorted(categories):
        usual, average, last = bp.category_stats(category_id, sums, past)
        out.append(CategoryStatsOut(category_id=category_id, typical_cents=usual, average_cents=average, last_month_cents=last))
    return out


@router.get("/evolution", response_model=BudgetEvolutionOut)
async def get_evolution(
    account_id: int,
    months: int = Query(default=6, ge=2, le=24),
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """The plan month by month: one row per envelope, then what it does not
    cover, then what was left. A cell has a target only for the months the
    envelope had an amount — earlier ones show what happened, uncompared."""
    account = await _account(db, pid, account_id)
    last = _month(month)
    start = await bp.load_plan_start(db, pid, account.id)
    # Only the months the plan is in force: none before its start.
    span = [m for m in bp.months_until(last, months) if start is None or m >= start]
    envelopes = await bp.load_envelopes(db, pid, account.id)
    if not span:
        return BudgetEvolutionOut(account_id=account.id, currency=account.currency or "EUR", months=[], current_month=last,
                                  rows=[], start_month=start)
    categories = await bp.profile_categories(db, pid)
    income_ids = {cid for cid, c in categories.items() if c.is_income}
    sums = await bp.load_sums(db, pid, account.id, span[0], last)

    rows: list[EvolutionRow] = []
    for e in envelopes:
        rows.append(EvolutionRow(
            key="unplanned" if e.kind == bp.UNPLANNED else f"envelope-{e.id}", name=e.name, kind=e.kind,
            reference_cents=e.in_force(last),
            cells=[EvolutionCell(month=m, realised_cents=e.realised(sums, m), target_cents=e.target(sums, m)) for m in span],
            category_ids=e.category_ids,
        ))
    if not any(e.kind == bp.UNPLANNED for e in envelopes) and any(sums.unplanned.get(m, 0) for m in span):
        # Marked expenses without a provision still have to show somewhere.
        rows.append(EvolutionRow(
            key="unplanned", name=bp.PROPOSAL_NAMES[bp.UNPLANNED], kind=bp.UNPLANNED, reference_cents=None,
            cells=[EvolutionCell(month=m, realised_cents=sums.unplanned.get(m, 0), target_cents=None) for m in span],
        ))
    outs = {m: bp.outside(sums, envelopes, income_ids, m) for m in span}
    for key, name, attr in (("outside_spent", "Hors enveloppes", "spent"), ("outside_received", "Revenus hors enveloppes", "received")):
        if any(getattr(outs[m], attr) for m in span):
            rows.append(EvolutionRow(
                key=key, name=name, kind="outside", reference_cents=None,
                cells=[EvolutionCell(month=m, realised_cents=getattr(outs[m], attr), target_cents=None) for m in span],
            ))
    left = {m: bp.remainder(sums, envelopes, income_ids, m) for m in span}
    rows.append(EvolutionRow(
        key="remainder", name="Reste du mois", kind="remainder", reference_cents=left[last][1],
        cells=[EvolutionCell(month=m, realised_cents=left[m][0], target_cents=left[m][1]) for m in span],
    ))
    return BudgetEvolutionOut(
        account_id=account.id, currency=account.currency or "EUR", months=span, current_month=last, rows=rows,
        start_month=start,
    )


@router.get("/suggestions", response_model=List[UnplannedSuggestion])
async def get_suggestions(
    account_id: int,
    months: int = Query(default=2, ge=1, le=13),
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Expenses of the last `months` months worth asking « imprévu ? » about.
    Only a suggestion: marking is the user's click (`is_unplanned` on the
    transaction), and so is "c'est normal"."""
    account = await _account(db, pid, account_id)
    categories = await bp.profile_categories(db, pid)
    envelope_of = {c: e.name for e in await bp.load_envelopes(db, pid, account.id) for c in e.category_ids}
    found = await bp.unusual_expenses(db, pid, account.id, _month(month), months, categories)
    return [
        UnplannedSuggestion(
            id=c.id, date=c.date, description=c.description, amount_cents=c.amount_cents,
            category_id=c.category_id, typical_cents=c.typical_cents, envelope_name=envelope_of.get(c.category_id),
        )
        for c in found
    ]


# ── Writing the plan ────────────────────────────────────────────────────────

def _check_plan(payload: BudgetPlanIn, categories: dict, account: Account, owned_ids: set[int],
                draft: bool = False) -> None:
    """Refuse a plan that would count a category twice, or on the wrong side.
    A `draft` is the editor's work in progress: a name still being typed is fine."""
    if sum(e.kind == bp.UNPLANNED for e in payload.envelopes) > 1:
        raise HTTPException(status_code=400, detail="Une seule enveloppe « Imprévus » par compte.")
    if len(payload.note or "") > NOTE_MAX:
        raise HTTPException(status_code=400, detail=f"La note du plan dépasse {NOTE_MAX} caractères.")
    eligible = bp.eligible_categories(categories, account.id)
    seen: set[int] = set()
    for e in payload.envelopes:
        if not e.name.strip() and not draft:
            raise HTTPException(status_code=400, detail="Chaque enveloppe doit avoir un nom.")
        if e.id is not None and e.id not in owned_ids:
            raise HTTPException(status_code=404, detail="Enveloppe introuvable")
        if e.kind == bp.UNPLANNED and e.category_ids:
            raise HTTPException(status_code=400, detail="L'enveloppe « Imprévus » ne contient pas de catégories : elle reçoit les dépenses que vous marquez.")
        if e.kind == bp.UNPLANNED and e.lines:
            raise HTTPException(status_code=400, detail="L'enveloppe « Imprévus » n'a pas de sous-lignes : c'est une provision.")
        if len(e.note or "") > NOTE_MAX:
            raise HTTPException(status_code=400, detail=f"La note de « {e.name.strip()} » dépasse {NOTE_MAX} caractères.")
        for line in e.lines or []:
            if not line.name.strip() and not draft:
                raise HTTPException(status_code=400, detail=f"Chaque sous-ligne de « {e.name.strip()} » doit avoir un nom.")
            if len(line.name.strip()) > LINE_NAME_MAX:
                raise HTTPException(status_code=400, detail=f"Le nom d'une sous-ligne ne dépasse pas {LINE_NAME_MAX} caractères.")
            if line.amount_cents < 0:
                raise HTTPException(status_code=400, detail="Un montant prévu ne peut pas être négatif.")
        for category_id, cents in (e.category_amounts or {}).items():
            if category_id not in e.category_ids:
                raise HTTPException(status_code=400, detail="Un montant est prévu pour une catégorie qui n'est pas dans l'enveloppe.")
            if cents < 0:
                raise HTTPException(status_code=400, detail="Un montant prévu ne peut pas être négatif.")
        for category_id in e.category_ids:
            category = categories.get(category_id)
            if category is None:
                raise HTTPException(status_code=404, detail="Catégorie introuvable")
            if category_id not in eligible:
                reason = (
                    "est réservée à un autre compte" if category.account_id not in (None, account.id)
                    else "regroupe des sous-catégories : choisissez-les une par une"
                )
                raise HTTPException(status_code=400, detail=f"« {category.name} » {reason}.")
            if category_id in seen:
                raise HTTPException(status_code=400, detail=f"« {category.name} » est dans deux enveloppes.")
            seen.add(category_id)
            if bool(category.is_income) != (e.kind == bp.INCOME):
                side = "de revenus" if category.is_income else "de dépenses"
                raise HTTPException(status_code=400, detail=f"« {category.name} » est une catégorie {side} : elle ne va pas dans cette enveloppe.")


def _amounts(e: EnvelopeIn) -> tuple[int, dict[int, int], list[tuple[None, str, int]]]:
    """(the envelope's amount, its per-category detail, its sub-lines). With
    either, the amount is their sum — whatever `amount_cents` says: two figures
    that must agree are one figure too many."""
    detail = dict(e.category_amounts or {})
    lines = [(None, line.name.strip(), line.amount_cents) for line in e.lines or []]
    if not detail and not lines:
        return e.amount_cents, detail, lines
    return sum(detail.values()) + sum(cents for _, _, cents in lines), detail, lines


def _note(text: Optional[str]) -> Optional[str]:
    """A note as stored: trailing blanks gone, nothing at all when empty."""
    text = (text or "").rstrip()
    return text or None


@router.post("/preview", response_model=BudgetPlanOut)
async def preview_plan(
    payload: BudgetPlanIn,
    account_id: int,
    month: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """What a plan being edited would read like — above all each envelope's
    typical month for the categories it currently holds, so the amount can be
    chosen knowingly. Saves nothing."""
    account = await _account(db, pid, account_id)
    month = _month(month)
    categories = await bp.profile_categories(db, pid)
    owned = set((await db.execute(select(BudgetEnvelope.id).where(
        BudgetEnvelope.profile_id == pid, BudgetEnvelope.account_id == account.id))).scalars())
    _check_plan(payload, categories, account, owned, draft=True)
    envelopes = []
    for e in payload.envelopes:
        amount, detail, lines = _amounts(e)
        envelopes.append(bp.Envelope(e.id, e.name, e.kind, sorted(e.category_ids), [(month, amount)], detail,
                                     lines, _note(e.note)))
    return await _plan_out(db, pid, account, month, envelopes, exists=False, note=_note(payload.note))


@router.put("", response_model=BudgetPlanOut)
async def save_plan(
    payload: BudgetPlanIn,
    account_id: int,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Save the account's whole plan, as the editor shows it: envelopes left
    out are deleted, the others updated in place. An amount that changed is
    planned from the current month on — past months keep what was planned."""
    account = await _account(db, pid, account_id)
    month = bp.current_month()
    categories = await bp.profile_categories(db, pid)
    existing = {
        row.id: row for row in (await db.execute(select(BudgetEnvelope).where(
            BudgetEnvelope.profile_id == pid, BudgetEnvelope.account_id == account.id,
        ))).scalars()
    }
    _check_plan(payload, categories, account, set(existing))
    start_month = None if payload.start_month is None else _month(payload.start_month)   # before any write
    in_force = {e.id: bp.amount_in_force(e.amounts, month) for e in await bp.load_envelopes(db, pid, account.id)}

    # Memberships and sub-lines are rewritten whole; they hang off envelopes, so they go first.
    await db.execute(delete(BudgetEnvelopeCategory).where(
        BudgetEnvelopeCategory.profile_id == pid, BudgetEnvelopeCategory.account_id == account.id))
    if existing:
        await db.execute(delete(BudgetEnvelopeLine).where(
            BudgetEnvelopeLine.profile_id == pid, BudgetEnvelopeLine.envelope_id.in_(set(existing))))
    removed = set(existing) - {e.id for e in payload.envelopes if e.id is not None}
    if removed:
        await db.execute(delete(BudgetEnvelopeAmount).where(
            BudgetEnvelopeAmount.profile_id == pid, BudgetEnvelopeAmount.envelope_id.in_(removed)))
        await db.execute(delete(BudgetEnvelope).where(
            BudgetEnvelope.profile_id == pid, BudgetEnvelope.id.in_(removed)))

    for position, e in enumerate(payload.envelopes):
        row = existing.get(e.id) if e.id is not None else None
        if row is None:
            row = BudgetEnvelope(profile_id=pid, account_id=account.id)
            db.add(row)
        row.name, row.kind, row.position, row.note = e.name.strip(), e.kind, position, _note(e.note)
        await db.flush()
        amount, detail, lines = _amounts(e)
        for category_id in e.category_ids:
            db.add(BudgetEnvelopeCategory(
                profile_id=pid, envelope_id=row.id, category_id=category_id, account_id=account.id,
                amount_cents=detail.get(category_id)))
        for line_position, (_, name, cents) in enumerate(lines):
            db.add(BudgetEnvelopeLine(profile_id=pid, envelope_id=row.id, name=name, amount_cents=cents,
                                      position=line_position))
        if in_force.get(row.id) != amount:
            await bp.set_amount(db, pid, row.id, month, amount)
    plan_note = (await db.execute(select(BudgetPlanNote).where(
        BudgetPlanNote.profile_id == pid, BudgetPlanNote.account_id == account.id))).scalar_one_or_none()
    if plan_note is None:
        plan_note = BudgetPlanNote(profile_id=pid, account_id=account.id)
        db.add(plan_note)
    plan_note.note = _note(payload.note)
    plan_note.start_month = start_month
    await db.commit()

    envelopes = await bp.load_envelopes(db, pid, account.id)
    return await _plan_out(db, pid, account, month, envelopes, exists=bool(envelopes), note=plan_note.note,
                           start_month=plan_note.start_month)


@router.put("/envelopes/{envelope_id}/amount", status_code=204)
async def set_envelope_amount(
    envelope_id: int,
    payload: EnvelopeAmountIn,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Change one envelope's monthly amount, from the current month on."""
    envelope = (await db.execute(select(BudgetEnvelope).where(
        BudgetEnvelope.id == envelope_id, BudgetEnvelope.profile_id == pid,
    ))).scalar_one_or_none()
    if envelope is None:
        raise HTTPException(status_code=404, detail="Enveloppe introuvable")
    detailed = (await db.execute(select(BudgetEnvelopeCategory.id).where(
        BudgetEnvelopeCategory.envelope_id == envelope.id, BudgetEnvelopeCategory.profile_id == pid,
        BudgetEnvelopeCategory.amount_cents.isnot(None),
    ).limit(1))).scalar_one_or_none()
    detailed = detailed or (await db.execute(select(BudgetEnvelopeLine.id).where(
        BudgetEnvelopeLine.envelope_id == envelope.id, BudgetEnvelopeLine.profile_id == pid,
    ).limit(1))).scalar_one_or_none()
    if detailed is not None:
        raise HTTPException(status_code=409, detail=(
            f"Le montant de « {envelope.name} » est la somme de ses lignes : "
            "modifiez-les dans « Modifier le plan »."))
    await bp.set_amount(db, pid, envelope.id, bp.current_month(), payload.amount_cents)
    await db.commit()
