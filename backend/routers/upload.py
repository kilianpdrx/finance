import json
import logging
from typing import Optional
from fastapi import APIRouter, Depends, File, UploadFile, Form, HTTPException, Query
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from dependencies import current_profile_id
from models import Transaction, BankProfile, Account, ImportBatch
from schemas import ConfirmResponse, BankProfileOut, BankProfileCreate, ImportBatchList, ImportBatchOut, UndoImportOut
from services.bank_detector import detect_bank, guess_columns, guess_confidence
from services.import_account import file_currency, suggest_account
from services.csv_parser import parse_csv
from services.categorizer import categorize_batch, evaluate_rules_batch
from services.category_source import manual_source, rule_source
from services.transfer_detector import detect_internal_transfers
from utils import generate_import_hash

logger = logging.getLogger(__name__)

router = APIRouter()

SQLITE_VAR_LIMIT = 900  # SQLite max variable number is 999; stay safely below

# A bank statement is a few hundred KB at most. Cap the upload so a mistaken
# drop (a video, a disk image) can't be read entirely into memory.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB


async def _read_capped(file: UploadFile) -> bytes:
    """Read an upload in chunks, rejecting anything over MAX_UPLOAD_BYTES."""
    buf = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        buf += chunk
        if len(buf) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Fichier trop volumineux (max {MAX_UPLOAD_BYTES // (1024 * 1024)} Mo).",
            )
    return bytes(buf)


async def _find_existing_hashes(db: AsyncSession, all_hashes: list, pid: int) -> set:
    """Query existing import_hashes (within the profile) in chunks."""
    existing: set = set()
    for i in range(0, len(all_hashes), SQLITE_VAR_LIMIT):
        chunk = all_hashes[i:i + SQLITE_VAR_LIMIT]
        result = await db.execute(
            select(Transaction.import_hash).where(
                Transaction.import_hash.in_(chunk), Transaction.profile_id == pid
            )
        )
        existing.update(row[0] for row in result)
    return existing


def _acct_hashes(transactions: list, account_id: int) -> list[str]:
    """Recompute account-scoped import hashes (so identical txns in different
    accounts/profiles don't collide on the global import_hash UNIQUE), including
    the debit/credit direction so opposite-sign same-amount rows stay distinct."""
    return [generate_import_hash(str(t.date), t.description, t.amount_cents, account_id, t.is_debit) for t in transactions]


def _build_profile_from_mapping(column_mapping: dict, date_format: str, encoding: str, delimiter: str):
    """Build a temporary BankProfile-like object from custom mapping."""
    class TempProfile:
        def __init__(self):
            self.id = None
            self.name = "Personnalisé"
            self.column_mapping = column_mapping
            self.date_format = date_format
            self.encoding = encoding
            self.delimiter = delimiter
            self.detection_fingerprint = None
    return TempProfile()


def _extract_raw_preview(file_bytes: bytes):
    """Extract raw CSV headers and first 5 rows for the column mapping UI."""
    import io as _io
    import csv as _csv

    raw_headers: list[str] = []
    raw_preview: list[list[str]] = []

    # Detect encoding: try strict first, fall back to latin-1
    import chardet as _chardet
    detected_enc = _chardet.detect(file_bytes).get("encoding") or "utf-8"

    encodings_to_try = []
    # Prioritize detected encoding
    if detected_enc.lower().replace("-", "") not in ("utf8", "ascii"):
        encodings_to_try.append(detected_enc)
    encodings_to_try.extend(["utf-8-sig", "utf-8", "latin-1", "windows-1252"])

    for delim in [";", ",", "\t", "|"]:
        for enc in encodings_to_try:
            try:
                # Use strict for utf-8 so it falls through to latin-1 on bad bytes
                err_mode = "strict" if enc.lower().startswith("utf") else "replace"
                text = file_bytes.decode(enc, errors=err_mode)
                reader = _csv.reader(_io.StringIO(text), delimiter=delim)
                rows = list(reader)
                if rows and len(rows[0]) >= 2:
                    raw_headers = [h.strip().lstrip("\ufeff") for h in rows[0]]
                    raw_preview = rows[1:6]
                    return raw_headers, raw_preview
            except Exception as e:
                # L'échec EST le signal « ce délimiteur n'est pas le bon » : on
                # essaie le suivant. En debug, parce qu'un import réussi en
                # produirait un ou deux à chaque fois.
                logger.debug("Delimiter %r rejected while sniffing headers: %s", delim, e)
                continue

    return raw_headers, raw_preview


@router.post("/detect")
async def detect(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    file_bytes = await _read_capped(file)
    filename = file.filename or ""
    logger.info("Detect request for file: %s (%d bytes)", filename, len(file_bytes))

    raw_headers, raw_preview = _extract_raw_preview(file_bytes)
    logger.info("Raw headers extracted: %s", raw_headers)

    profile = await detect_bank(file_bytes, filename, db, pid)
    currency = None
    suggested = None

    if profile:
        currency = file_currency(file_bytes, profile)
        try:
            transactions, _report = parse_csv(file_bytes, profile)
            # The account the file itself points at (rows already there, a balance
            # that continues), only among accounts in the file's currency.
            suggested = await suggest_account(db, pid, transactions, currency)
            preview = [
                {
                    "date": str(t.date),
                    "description": t.description,
                    "amount_cents": t.amount_cents,
                    "is_debit": t.is_debit,
                    "balance_after_cents": t.balance_after_cents,
                }
                for t in transactions[:20]
            ]
            profile_out = BankProfileOut.model_validate(profile)
        except Exception as e:
            logger.error("parse_csv failed for detected profile '%s': %s", profile.name, e)
            preview = []
            profile_out = BankProfileOut.model_validate(profile)
    else:
        preview = []
        profile_out = None

    # When no saved profile matched, offer a best-effort column mapping so the
    # manual-mapping UI can pre-select the likely field for each column.
    column_guesses = guess_columns(raw_headers) if (profile is None and raw_headers) else {}

    return {
        "profile": profile_out,
        "preview": preview,
        "filename": filename,
        "raw_headers": raw_headers,
        "raw_preview": raw_preview,
        "detected": profile is not None,
        "column_guesses": column_guesses,
        "confidence": guess_confidence(column_guesses),
        # What the file says of itself: its currency column, and the account its
        # rows point at ({account_id, duplicates, balance}) when one clearly wins.
        "file_currency": currency,
        "suggested_account": suggested,
    }


@router.post("/parse-preview")
async def parse_preview(
    file: UploadFile = File(...),
    profile_id: Optional[int] = Form(None),
    account_id: Optional[int] = Form(None),
    column_mapping: Optional[str] = Form(None),
    date_format: Optional[str] = Form(None),
    encoding: Optional[str] = Form(None),
    delimiter: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Parse CSV and return all transactions with auto-assigned categories for review."""
    file_bytes = await _read_capped(file)
    logger.info("parse-preview: file=%s profile_id=%s", file.filename, profile_id)

    if profile_id:
        result = await db.execute(select(BankProfile).where(BankProfile.id == profile_id, BankProfile.profile_id == pid))
        profile = result.scalar_one_or_none()
        if not profile:
            raise HTTPException(status_code=404, detail="Profil bancaire introuvable")
    elif column_mapping:
        try:
            mapping_dict = json.loads(column_mapping)
        except json.JSONDecodeError as e:
            raise HTTPException(status_code=400, detail=f"column_mapping JSON invalide: {e}")
        profile = _build_profile_from_mapping(
            mapping_dict,
            date_format or "%d/%m/%Y",
            encoding or "utf-8",
            delimiter or ";",
        )
    else:
        profile = await detect_bank(file_bytes, file.filename or "", db, pid)
        if not profile:
            raise HTTPException(
                status_code=400,
                detail="Aucun profil bancaire détecté. Veuillez configurer la correspondance des colonnes.",
            )

    try:
        transactions, report = parse_csv(file_bytes, profile)
    except Exception as e:
        logger.error("parse_csv error: %s", e)
        raise HTTPException(status_code=422, detail=str(e))

    if not transactions:
        logger.warning("parse_csv returned 0 transactions — check column mapping and date format")

    # Account-scoped hashes when the destination account is known (matches confirm),
    # plus the legacy no-account hashes so rows imported by older versions (which
    # stored that format) are still recognised as duplicates.
    hashes = _acct_hashes(transactions, account_id) if account_id is not None else [t.import_hash for t in transactions]
    legacy_hashes = [t.import_hash for t in transactions]
    existing_hashes = await _find_existing_hashes(db, hashes + legacy_hashes, pid)

    from models import Category as CatModel
    cats_result = await db.execute(select(CatModel).where(CatModel.profile_id == pid))
    cat_map = {c.id: {"name": c.name, "color": c.color} for c in cats_result.scalars()}

    # Flag duplicates (existing + intra-file) up front.
    dup_flags: list[bool] = []
    seen_hashes: set = set()
    for h, lh in zip(hashes, legacy_hashes):
        dup_flags.append(h in existing_hashes or lh in existing_hashes or h in seen_hashes)
        seen_hashes.add(h)

    # Evaluate rules once for EVERY row against the DESTINATION account (parse_csv
    # leaves account_id=0), so account-scoped rules fire here exactly as on confirm.
    # A row whose matching rules disagree gets no category and is flagged
    # (category_conflict), with the rules involved so the review step can show them.
    eval_dicts = []
    for t in transactions:
        d = t.model_dump()
        if account_id is not None:
            d["account_id"] = account_id
        eval_dicts.append(d)
    rule_eval = await evaluate_rules_batch(eval_dicts, db, pid)

    result_rows = []
    for i, (t, h) in enumerate(zip(transactions, hashes)):
        is_duplicate = dup_flags[i]
        ev = rule_eval[i]
        cat_id = t.category_id
        cat_source = None
        if cat_id is None and not is_duplicate:
            cat_id, cat_source = ev.category_id, ev.source
        result_rows.append({
            "date": str(t.date),
            "description": t.description,
            "amount_cents": t.amount_cents,
            "is_debit": t.is_debit,
            "balance_after_cents": t.balance_after_cents,
            "import_hash": h,
            "category_id": cat_id,
            "category_name": cat_map.get(cat_id, {}).get("name") if cat_id else None,
            "is_duplicate": is_duplicate,
            "categorization_source": cat_source,
            "category_conflict": ev.conflict,
            "conflict_rule_ids": ev.rule_ids if ev.conflict else [],
        })


    return {
        "transactions": result_rows,
        "total": len(result_rows),
        "duplicates": sum(1 for r in result_rows if r["is_duplicate"]),
        # Rows the parser had to drop, so the UI can explain a short import
        # instead of silently showing fewer transactions than the file contains.
        "skipped": report.as_dict(),
        # The currency the file declares, so the review can say when the chosen
        # account is in another one (a CHF statement aimed at a EUR account).
        "file_currency": file_currency(file_bytes, profile),
    }


@router.post("/save-profile", response_model=BankProfileOut, status_code=201)
async def save_profile(
    payload: BankProfileCreate,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Save or update a bank profile from the column mapping UI."""
    existing = await db.execute(select(BankProfile).where(BankProfile.name == payload.name, BankProfile.profile_id == pid))
    profile = existing.scalar_one_or_none()
    if profile:
        # Update existing profile
        for field, value in payload.model_dump().items():
            if field != "name":
                setattr(profile, field, value)
        await db.commit()
        await db.refresh(profile)
        logger.info("Updated bank profile: %s (id=%s)", profile.name, profile.id)
    else:
        profile = BankProfile(**payload.model_dump(), profile_id=pid)
        db.add(profile)
        await db.commit()
        await db.refresh(profile)
        logger.info("Saved new bank profile: %s (id=%s)", profile.name, profile.id)
    return profile


@router.post("/confirm", response_model=ConfirmResponse)
async def confirm(
    file: UploadFile = File(...),
    account_id: int = Form(...),
    profile_id: Optional[int] = Form(None),
    column_mapping: Optional[str] = Form(None),
    date_format: Optional[str] = Form(None),
    encoding: Optional[str] = Form(None),
    delimiter: Optional[str] = Form(None),
    category_overrides: Optional[str] = Form(None),
    force_import_hashes: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    file_bytes = await _read_capped(file)
    logger.info("confirm: file=%s account_id=%s profile_id=%s", file.filename, account_id, profile_id)

    overrides: dict = {}
    if category_overrides:
        try:
            overrides = json.loads(category_overrides)
        except Exception as e:
            # Silencieux, l'import se poursuivait en ignorant les catégories que
            # l'utilisateur venait de choisir à l'écran de revue.
            logger.warning("Import: category_overrides unreadable, choices ignored: %s", e)

    force_hashes: set = set()
    if force_import_hashes:
        try:
            force_hashes = set(json.loads(force_import_hashes))
        except Exception as e:
            # Sans ces empreintes, les lignes que l'utilisateur a explicitement
            # forcées repassent pour des doublons et sont écartées.
            logger.warning("Import: force_import_hashes unreadable, forced rows will be skipped: %s", e)

    if profile_id:
        result = await db.execute(select(BankProfile).where(BankProfile.id == profile_id, BankProfile.profile_id == pid))
        profile = result.scalar_one_or_none()
        if not profile:
            raise HTTPException(status_code=404, detail="Profil bancaire introuvable")
    elif column_mapping:
        try:
            mapping_dict = json.loads(column_mapping)
        except json.JSONDecodeError as e:
            raise HTTPException(status_code=400, detail=f"column_mapping JSON invalide: {e}")
        profile = _build_profile_from_mapping(
            mapping_dict,
            date_format or "%d/%m/%Y",
            encoding or "utf-8",
            delimiter or ";",
        )
    else:
        profile = await detect_bank(file_bytes, file.filename or "", db, pid)
        if not profile:
            raise HTTPException(
                status_code=400,
                detail="Aucun profil bancaire détecté. Veuillez spécifier un profil ou configurer la correspondance des colonnes.",
            )

    try:
        transactions, report = parse_csv(file_bytes, profile)
    except Exception as e:
        logger.error("parse_csv error during confirm: %s", e)
        raise HTTPException(status_code=422, detail=str(e))

    # Determine the account's currency (scoped to the active profile).
    acc_result = await db.execute(select(Account).where(Account.id == account_id, Account.profile_id == pid))
    acc_obj = acc_result.scalar_one_or_none()
    if not acc_obj:
        raise HTTPException(status_code=404, detail="Compte introuvable")
    account_currency = acc_obj.currency or "EUR"

    # Account-scoped hashes for new inserts (collision-safe on the global UNIQUE),
    # plus the legacy no-account hashes so duplicates imported by older versions
    # (which stored that format) are still recognised.
    hashes = _acct_hashes(transactions, account_id)
    legacy_hashes = [t.import_hash for t in transactions]
    existing_hashes = await _find_existing_hashes(db, hashes + legacy_hashes, pid)

    # Create import batch
    batch = ImportBatch(
        account_id=account_id,
        profile_id=pid,
        filename=file.filename,
        transaction_count=0,
    )
    db.add(batch)
    await db.flush()  # get batch.id

    imported = 0
    skipped = 0
    categorized = 0

    import hashlib as _hl
    import time as _time

    # Categorize (once) every uncategorized, importable row against the DESTINATION
    # account, so account-scoped rules fire. A row is a duplicate when EITHER its
    # account-scoped or its legacy hash already exists in the profile. Results are
    # mapped by index so a skipped intra-file duplicate never shifts another's category.
    to_categorize = []  # (index, txn_dict)
    for i, (t, h, lh) in enumerate(zip(transactions, hashes, legacy_hashes)):
        is_dup = h in existing_hashes or lh in existing_hashes
        if (not is_dup or h in force_hashes) and h not in overrides and t.category_id is None:
            txn_dict = t.model_dump()
            txn_dict['account_id'] = account_id
            to_categorize.append((i, txn_dict))

    cat_results = await categorize_batch([d for _, d in to_categorize], db, pid)
    cat_by_index = {idx: cat_results[k] for k, (idx, _) in enumerate(to_categorize)}

    for i, (t, h, lh) in enumerate(zip(transactions, hashes, legacy_hashes)):
        is_dup = h in existing_hashes or lh in existing_hashes
        is_forced_dup = is_dup and h in force_hashes
        if is_dup and h not in force_hashes:
            skipped += 1
            continue

        # Who chose the category: the user in the review step (or the file
        # itself), or a rule. Recorded so the list can tell them apart.
        if h in overrides:
            cat_id = overrides[h]
            cat_source = manual_source(cat_id)
        elif t.category_id is None:
            cat_id = cat_by_index.get(i, (None, None))[0]
            cat_source = rule_source(cat_id)
        else:
            cat_id = t.category_id
            cat_source = manual_source(cat_id)


        # For force-imported duplicates, generate a unique hash
        final_hash = h
        if is_forced_dup:
            final_hash = _hl.sha256(f"{h}|force|{_time.time_ns()}".encode()).hexdigest()

        txn = Transaction(
            account_id=account_id,
            profile_id=pid,
            date=t.date,
            description=t.description,
            amount_cents=t.amount_cents,
            currency=account_currency,
            category_id=cat_id,
            category_source=cat_source,
            is_debit=t.is_debit,
            balance_after_cents=t.balance_after_cents,
            import_batch_id=batch.id,
            import_hash=final_hash,
            # Keep the foreign amount only when it really is foreign; storing the
            # account currency again would just be noise on every row.
            original_amount_cents=(
                t.original_amount_cents
                if t.original_currency and t.original_currency != account_currency
                else None
            ),
            original_currency=(
                t.original_currency
                if t.original_currency and t.original_currency != account_currency
                else None
            ),
        )
        db.add(txn)
        existing_hashes.add(final_hash)
        imported += 1
        if cat_id is not None:
            categorized += 1

    batch.transaction_count = imported
    batch_id = batch.id
    if imported == 0:
        await db.delete(batch)
        batch_id = None
    # A saved bank profile remembers where its files go: the next preview opens there.
    if isinstance(profile, BankProfile) and profile.id is not None:
        profile.last_account_id = account_id
    await db.commit()
    logger.info("Import complete: %d imported, %d skipped (duplicates)", imported, skipped)

    # Detect internal transfers after importing (scoped to the profile)
    await detect_internal_transfers(db, pid)

    return ConfirmResponse(
        imported=imported, skipped=skipped, total=imported + skipped,
        categorized=categorized, unparsed=report.as_dict(), batch_id=batch_id,
    )


# ── Imports: what each one brought, and undoing one ───────────────────────────

def _account_filter(account_ids: Optional[str]) -> list[int]:
    try:
        return [int(x) for x in (account_ids or "").split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="account_ids : une liste d'identifiants séparés par des virgules.")


@router.get("/batches", response_model=ImportBatchList)
async def list_import_batches(
    account_ids: Optional[str] = Query(None, description="Comptes, séparés par des virgules"),
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Imports, most recent first, with what is left of each: its rows still
    there, how many have a category, how many were changed by hand since. An
    import whose rows are all gone is not listed — there is nothing left to see
    or to undo."""
    edited = or_(Transaction.category_source == "manual", Transaction.is_manually_reviewed.is_(True),
                 Transaction.is_manually_edited.is_(True))
    q = (
        select(
            ImportBatch.id, ImportBatch.filename, ImportBatch.created_at, ImportBatch.account_id,
            Account.name, Account.bank_name, Account.currency,
            func.count(Transaction.id),
            func.sum(case((Transaction.category_id.is_not(None), 1), else_=0)),
            func.sum(case((edited, 1), else_=0)),
        )
        .join(Transaction, Transaction.import_batch_id == ImportBatch.id)
        .join(Account, Account.id == ImportBatch.account_id)
        .where(ImportBatch.profile_id == pid, Transaction.profile_id == pid)
        .group_by(ImportBatch.id)
    )
    accounts = _account_filter(account_ids)
    if accounts:
        q = q.where(ImportBatch.account_id.in_(accounts))
    total = (await db.execute(select(func.count()).select_from(q.subquery()))).scalar() or 0
    rows = (await db.execute(
        q.order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc()).limit(limit).offset(offset)
    )).all()
    return ImportBatchList(total=total, items=[
        ImportBatchOut(
            id=r[0], filename=r[1], created_at=r[2], account_id=r[3], account_name=r[4],
            account_bank=r[5], account_currency=r[6], transactions=r[7],
            categorized=r[8] or 0, edited=r[9] or 0,
        ) for r in rows
    ])


@router.delete("/batches/{batch_id}", response_model=UndoImportOut)
async def undo_import(
    batch_id: int,
    db: AsyncSession = Depends(get_db),
    pid: int = Depends(current_profile_id),
):
    """Undo one import: its transactions go, and the import with them; the file
    can be imported again (into the right account, typically).

    A transaction elsewhere that the transfer detector had PAIRED with one of
    them loses that pairing and its transfer mark: the pairing came from rows
    that should not have been there. Detection then runs again, so a real
    transfer finds its real other half. Categories, rules and every other
    import are left as they are."""
    batch = (await db.execute(select(ImportBatch).where(
        ImportBatch.id == batch_id, ImportBatch.profile_id == pid))).scalar_one_or_none()
    if batch is None:
        raise HTTPException(status_code=404, detail="Import introuvable")

    own = select(Transaction.id).where(Transaction.import_batch_id == batch.id, Transaction.profile_id == pid)
    unpaired = (await db.execute(
        update(Transaction)
        .where(Transaction.profile_id == pid, Transaction.transfer_pair_id.in_(own),
               Transaction.import_batch_id.is_distinct_from(batch.id))
        .values(transfer_pair_id=None, is_internal_transfer=False)
    )).rowcount or 0
    removed = (await db.execute(
        Transaction.__table__.delete().where(Transaction.import_batch_id == batch.id, Transaction.profile_id == pid)
    )).rowcount or 0
    await db.delete(batch)
    await db.commit()
    logger.info("Import %d undone: %d transaction(s) removed, %d transfer(s) unpaired", batch_id, removed, unpaired)

    if unpaired:
        await detect_internal_transfers(db, pid)
    return UndoImportOut(removed=removed, unpaired=unpaired)
