from __future__ import annotations
import datetime as _dt
from datetime import date, datetime
from typing import Any, Dict, Literal, Optional, List
from pydantic import BaseModel, ConfigDict, Field, field_validator


CURRENCY_SYMBOLS = {
    "EUR": "€", "CHF": "CHF", "USD": "$", "GBP": "£", "JPY": "¥", "CAD": "CA$",
}


DEFAULT_MODULES = ["banking", "budgeting", "investments", "goals", "loans"]

class ProfileCreate(BaseModel):
    name: str
    color: str = "#6366f1"
    enabled_modules: List[str] = DEFAULT_MODULES

class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    enabled_modules: Optional[List[str]] = None

class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    color: str
    is_default: bool
    enabled_modules: List[str] = DEFAULT_MODULES

    @field_validator("enabled_modules", mode="before")
    @classmethod
    def _default_when_null(cls, v):
        """A stored NULL must not 500 the endpoint.

        Pydantic only applies a field default when the attribute is *absent*, not
        when it's None — so a profile row whose enabled_modules is NULL (e.g. one
        inserted by raw SQL, which bypasses the ORM-level default) would fail
        validation and take the whole /api/profiles response down with it.
        """
        return DEFAULT_MODULES if v is None else v

    # Whether switching to this profile asks for a PIN. Never the PIN or its hash.
    has_pin: bool = False


class ProfilePinUnlock(BaseModel):
    # Numbers are taken as text: a type error would quote the value back in the
    # 422, and the PIN must never appear in an answer.
    model_config = ConfigDict(coerce_numbers_to_str=True)
    pin: Optional[str] = None


class ProfilePinSet(BaseModel):
    """Set, change (`current_pin` needed) or remove (`pin` null) a profile's PIN."""
    model_config = ConfigDict(coerce_numbers_to_str=True)
    pin: Optional[str] = None
    current_pin: Optional[str] = None


class ProfileUnlockOut(BaseModel):
    token: str


class ProfilePinOut(BaseModel):
    has_pin: bool
    # A fresh unlock token for the tab that set the PIN, so it is not locked out.
    token: Optional[str] = None


def cents_to_display(cents: int, currency: str = "EUR") -> str:
    """Convert integer cents to French-formatted string: 1234567 -> '12 345,67 €'"""
    negative = cents < 0
    abs_cents = abs(cents)
    euros = abs_cents // 100
    centimes = abs_cents % 100
    euros_str = f"{euros:,}".replace(",", "\u00a0")  # non-breaking space
    sym = CURRENCY_SYMBOLS.get(currency.upper(), currency) if currency else "€"
    result = f"{euros_str},{centimes:02d} {sym}"
    return f"-{result}" if negative else result


# ── Loan Details ─────────────────────────────────────────────────────────────

class LoanDetailsBase(BaseModel):
    principal_cents: Optional[int] = None
    interest_rate_pct: Optional[float] = None
    monthly_payment_cents: Optional[int] = None
    term_months: Optional[int] = None
    start_date: Optional[date] = None

class LoanDetailsCreate(LoanDetailsBase):
    pass

class LoanDetailsUpdate(LoanDetailsBase):
    pass

class LoanDetailsOut(LoanDetailsBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int

# ── Account ──────────────────────────────────────────────────────────────────

class AccountBase(BaseModel):
    name: str
    bank_name: str
    account_type: str = "courant"
    currency: str = "EUR"
    color: str = "#6366f1"

class AccountCreate(AccountBase):
    loan_details: Optional[LoanDetailsCreate] = None

class AccountUpdate(BaseModel):
    name: Optional[str] = None
    bank_name: Optional[str] = None
    account_type: Optional[str] = None
    currency: Optional[str] = None
    color: Optional[str] = None
    is_active: Optional[bool] = None
    loan_details: Optional[LoanDetailsUpdate] = None


# ── AccountBalanceSnapshot ────────────────────────────────────────────────────

class AccountBalanceSnapshotCreate(BaseModel):
    date: date
    amount_cents: int
    contribution_cents: int = 0
    currency: str = "EUR"
    notes: Optional[str] = None

class AccountBalanceSnapshotOut(AccountBalanceSnapshotCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    created_at: datetime

class AccountOut(AccountBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    is_active: bool
    created_at: datetime
    loan_details: Optional[LoanDetailsOut] = None

# ── Goals ────────────────────────────────────────────────────────────────────

class GoalBase(BaseModel):
    name: str
    target_amount_cents: int
    deadline: Optional[date] = None
    color: str = "#6366f1"
    icon: str = "target"
    linked_account_id: Optional[int] = None

class GoalCreate(GoalBase):
    # Optional seed for a manual goal: recorded as an initial contribution.
    initial_amount_cents: int = 0

class GoalUpdate(BaseModel):
    name: Optional[str] = None
    target_amount_cents: Optional[int] = None
    deadline: Optional[date] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    linked_account_id: Optional[int] = None

class GoalOut(GoalBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    # Computed server-side (linked-account balance, or sum of contributions).
    current_amount_cents: int = 0
    progress_pct: float = 0.0
    is_linked: bool = False
    linked_account_name: Optional[str] = None
    monthly_needed_cents: Optional[int] = None  # to reach target by the deadline
    projected_months: Optional[int] = None      # at the observed pace, months to target
    projected_date: Optional[date] = None       # calendar month the target is reached


class GoalContributionCreate(BaseModel):
    date: date
    amount_cents: int  # signed: + deposit, - withdrawal
    note: Optional[str] = None

class GoalContributionOut(GoalContributionCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    goal_id: int
    created_at: datetime


# ── Loans (amortization) ──────────────────────────────────────────────────────

class LoanExtraPaymentCreate(BaseModel):
    date: date
    amount_cents: int
    note: Optional[str] = None

class LoanExtraPaymentOut(LoanExtraPaymentCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    created_at: datetime


# ── Transaction ───────────────────────────────────────────────────────────────

class TransactionBase(BaseModel):
    account_id: int
    date: date
    description: str
    amount_cents: int
    currency: str = "EUR"
    category_id: Optional[int] = None
    subcategory: Optional[str] = None
    is_debit: bool
    balance_after_cents: Optional[int] = None
    notes: Optional[str] = None

class TransactionCreate(TransactionBase):
    import_hash: str
    # Foreign amount as charged, when the statement provides one.
    original_amount_cents: Optional[int] = None
    original_currency: Optional[str] = None

class TransactionCreateManual(TransactionBase):
    pass

class TransactionUpdate(BaseModel):
    # Core fields — editing any of these flags the transaction as manually edited.
    account_id: Optional[int] = None
    # NB: use the aliased type — a field literally named `date` would otherwise
    # shadow the `date` type via its `= None` default (with `from __future__
    # import annotations`), making pydantic emit a null-only schema.
    date: Optional[_dt.date] = None
    description: Optional[str] = None
    amount_cents: Optional[int] = None
    currency: Optional[str] = None
    is_debit: Optional[bool] = None
    # Classification / metadata — editing these does NOT set the edited badge.
    category_id: Optional[int] = None
    subcategory: Optional[str] = None
    notes: Optional[str] = None
    is_manually_reviewed: Optional[bool] = None
    is_internal_transfer: Optional[bool] = None
    # Budget plan: true = unplanned expense, false = "c'est normal", null = undo the answer.
    is_unplanned: Optional[bool] = None

class TransactionOut(TransactionBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    is_manually_reviewed: bool = False
    is_manually_edited: bool = False
    is_internal_transfer: bool = False
    category_conflict: bool = False  # >= 2 distinct categories match via rules
    conflict_categories: List[str] = []  # names of the categories in conflict
    conflict_rule_ids: List[int] = []    # the rules that disagree, so the UI can open them
    category_source: Optional[str] = None  # "rule" (classified automatically) | "manual"
    is_unplanned: Optional[bool] = None    # budget plan: marked as an unplanned expense
    # Set when the row was classified BY HAND and the rules all agree on another
    # category: that category, and the rules that say so (« ≠ règle » badge).
    rule_category_id: Optional[int] = None
    disagreeing_rule_ids: List[int] = []
    import_hash: str
    import_batch_id: Optional[int] = None
    created_at: datetime
    amount_display: Optional[str] = None
    account_name: Optional[str] = None
    original_amount_cents: Optional[int] = None
    original_currency: Optional[str] = None

    @classmethod
    def from_orm_with_display(cls, obj) -> "TransactionOut":
        out = cls.model_validate(obj)
        out.amount_display = cents_to_display(obj.amount_cents, getattr(obj, 'currency', 'EUR') or 'EUR')
        # account_name set externally if needed (avoid lazy-load issues)
        return out


# ── Category ──────────────────────────────────────────────────────────────────

class CategoryBase(BaseModel):
    name: str
    parent_id: Optional[int] = None
    color: str = "#94a3b8"
    icon: str = "tag"
    is_income: bool = False
    expense_type: Optional[str] = None
    is_investment: bool = False
    account_id: Optional[int] = None

class CategoryCreate(CategoryBase):
    pass

class CategoryUpdate(BaseModel):
    name: Optional[str] = None
    parent_id: Optional[int] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    is_income: Optional[bool] = None
    expense_type: Optional[str] = None
    is_investment: Optional[bool] = None
    account_id: Optional[int] = None
    archived: Optional[bool] = None
    archive_dismissed: Optional[bool] = None

class CategoryOut(CategoryBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    archived: bool = False
    archived_at: Optional[datetime] = None


# ── CategoryRule ──────────────────────────────────────────────────────────────

class RuleCondition(BaseModel):
    field: str      # "description", "amount"
    operator: str   # "contains", "not_contains", "word", "startswith", "regex", "equals", ">", "<", ">=", "<="
    value: str      # Value to match against

class CategoryRuleBase(BaseModel):
    conditions: List[RuleCondition] = []
    category_id: int
    is_active: bool = True
    account_id: Optional[int] = None
    logic_operator: str = "AND"

class CategoryRuleCreate(CategoryRuleBase):
    pass

class CategoryRuleUpdate(BaseModel):
    conditions: Optional[List[RuleCondition]] = None
    category_id: Optional[int] = None
    is_active: Optional[bool] = None
    account_id: Optional[int] = None
    logic_operator: Optional[str] = None

class CategoryRuleOut(CategoryRuleBase):
    model_config = ConfigDict(from_attributes=True)
    id: int


# ── BankProfile ───────────────────────────────────────────────────────────────

class BankProfileBase(BaseModel):
    name: str
    column_mapping: dict
    date_format: str = "%d/%m/%Y"
    encoding: str = "utf-8"
    delimiter: str = ";"
    detection_fingerprint: Optional[dict] = None

class BankProfileCreate(BankProfileBase):
    pass

class BankProfileUpdate(BaseModel):
    name: Optional[str] = None
    column_mapping: Optional[dict] = None
    date_format: Optional[str] = None
    encoding: Optional[str] = None
    delimiter: Optional[str] = None
    detection_fingerprint: Optional[dict] = None

class BankProfileOut(BankProfileBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    last_account_id: Optional[int] = None   # where this bank's files went last time


# ── Analytics ─────────────────────────────────────────────────────────────────

class CurrencyBalance(BaseModel):
    currency: str
    native_cents: int      # summed balance in the account's own currency
    converted_cents: int   # the same, converted to the summary's `currency`

class AnalyticsCurrency(BaseModel):
    currency: str


class AnalyticsSummary(BaseModel):
    total_income_cents: int
    total_expenses_cents: int
    net_cash_flow_cents: int
    net_worth_cents: int                      # net worth WITH loan debt subtracted
    net_worth_excl_loans_cents: int = 0       # net worth if loans are ignored
    total_loans_cents: int = 0                # outstanding loan debt (positive)
    total_income_display: str
    total_expenses_display: str
    net_cash_flow_display: str
    net_worth_display: str
    net_worth_excl_loans_display: str = ""
    total_loans_display: str = ""
    last_transaction_date: Optional[str] = None
    base_currency: str = "EUR"                # the profile's reporting currency
    # What every amount above is in: the selected accounts' shared currency, else
    # the base currency (routers/analytics.py: scope_currency).
    currency: str = "EUR"
    net_worth_by_currency: List[CurrencyBalance] = []
    # True when at least one amount could not be converted to the base currency
    # (a missing FX rate) — the totals are provisional and the UI should flag it.
    fx_incomplete: bool = False

class NetWorthChange(BaseModel):
    """The net worth of today against the end of last month, loans deducted.
    None: no account had a known balance last month (or it was 0, for the percentage)."""
    change_cents: Optional[int]
    change_percent: Optional[float]

class CashFlowMonth(BaseModel):
    month: str
    income_cents: int
    expenses_cents: int
    net_cents: int

class CategoryBreakdown(BaseModel):
    category_id: Optional[int]
    category_name: str
    parent_id: Optional[int] = None   # top-level parent, for subcategory roll-up
    total_cents: int
    count: int
    percentage: float

class RecurringMember(BaseModel):
    """One real transaction of a recurring group."""
    id: int
    date: date
    description: str          # the label as the bank wrote it
    amount_cents: int
    account_id: Optional[int]
    category_id: Optional[int]


class RecurringTransaction(BaseModel):
    description: str          # cleaned-up keyword, for display
    # A fragment that really appears in every label of the group — what a
    # "contains" rule must be built from. `description` drops reference numbers
    # from the middle of the label, so it often matches no real transaction.
    rule_pattern: str
    occurrences: int
    avg_amount_cents: int
    currency: str             # the group's own currency (groups never mix two)
    last_date: date
    category_id: Optional[int]
    # The group's real rows, most recent first — what the list unfolds under it.
    transactions: List[RecurringMember] = []



# ── BudgetEntry ───────────────────────────────────────────────────────────────

class BudgetEntryBase(BaseModel):
    category_id: int
    month: str  # "YYYY-MM"
    expected_amount_cents: int = 0
    account_id: Optional[int] = None

class BudgetEntryCreate(BudgetEntryBase):
    pass

class BudgetEntryUpdate(BaseModel):
    expected_amount_cents: Optional[int] = None

class BudgetEntryOut(BudgetEntryBase):
    model_config = ConfigDict(from_attributes=True)
    id: int


class PlannedCellEntry(BaseModel):
    id: int
    account_id: Optional[int]            # None: typed in « Tous »
    amount_cents: int                    # in the table's currency
    state: Literal["done", "planned", "confirm"]


class BudgetTableCell(BaseModel):
    month: str
    actual_cents: int
    expected_cents: int
    # Planned-expense layer (forecast, separate from the manual expected adjustment),
    # decided by the API entry by entry (`budget_full`, planned_cell).
    planned_cents: int = 0               # every entry of the cell
    planned_matched: bool = False        # all of them confirmed
    planned_id: Optional[int] = None     # set when the cell holds exactly one entry
    planned_count: int = 0
    planned_state: Literal["none", "planned", "confirm"] = "none"
    planned_active_cents: int = 0        # still a forecast: added to the displayed value
    # Every entry, each with its own state: a cell holding several can still act on
    # each one — an entry typed in « Tous » belongs to no account view.
    planned_entries: List[PlannedCellEntry] = []

class BudgetTableRow(BaseModel):
    category_id: Optional[int]
    category_name: str
    category_color: str
    parent_id: Optional[int] = None   # top-level parent, for subcategory roll-up
    is_investment: bool = False
    cells: List[BudgetTableCell]
    total_actual_cents: int
    total_expected_cents: int

class PlannedExpenseCreate(BaseModel):
    category_id: int
    month: str  # "YYYY-MM"
    amount_cents: int
    account_id: Optional[int] = None

class PlannedExpenseRecurring(BaseModel):
    category_id: int
    start_month: str  # "YYYY-MM"
    amount_cents: int
    account_id: Optional[int] = None
    every_n_months: int = 1
    end_mode: str = "year"          # "year" | "count" | "until"
    count: Optional[int] = None     # for end_mode="count"
    end_month: Optional[str] = None  # for end_mode="until"

class PlannedExpenseUpdate(BaseModel):
    amount_cents: Optional[int] = None
    matched: Optional[bool] = None

class PlannedExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    category_id: int
    account_id: Optional[int] = None
    month: str
    amount_cents: int
    matched: bool = False


class BudgetTableResponse(BaseModel):
    months: List[str]
    rows: List[BudgetTableRow]
    column_totals_actual: List[int]
    column_totals_expected: List[int]


class BudgetSectionRow(BaseModel):
    section: str  # "revenus" | "depenses_fixes" | "depenses_variables"
    section_label: str
    rows: List[BudgetTableRow]
    section_totals: BudgetTableRow


class BudgetFullResponse(BaseModel):
    months: List[str]
    sections: List[BudgetSectionRow]
    reste_row: BudgetTableRow
    grand_total_row: BudgetTableRow
    account_id: Optional[int] = None
    # The currency every amount is in: the account's, or — several accounts — the
    # one they share, else the base currency (each month converted at its rate).
    currency: str = "EUR"
    # A rate was missing: some amounts were added without being converted.
    fx_incomplete: bool = False


# ── Budget plan (envelopes) ──────────────────────────────────────────────────

EnvelopeKind = Literal["income", "expense", "goal", "unplanned"]


class EnvelopeLineIn(BaseModel):
    """A sub-line that is not a category (« Épargne », « Actions »)."""
    name: str
    amount_cents: int = 0


class EnvelopeIn(BaseModel):
    id: Optional[int] = None          # None = a new envelope
    name: str
    kind: EnvelopeKind
    amount_cents: int = Field(default=0, ge=0)
    category_ids: List[int] = []
    # The detail: what is planned for a category alone, {category_id: cents}.
    # With at least one, the envelope's amount is their sum and `amount_cents`
    # is not read (a category left out counts for 0).
    category_amounts: Optional[Dict[int, int]] = None
    # Sub-lines, in their order. They join the sum exactly like category amounts.
    lines: Optional[List[EnvelopeLineIn]] = None
    note: Optional[str] = None


class BudgetPlanIn(BaseModel):
    envelopes: List[EnvelopeIn]
    note: Optional[str] = None        # about the account's plan as a whole
    # "YYYY-MM": the plan is in force from that month. None: from its first amount.
    start_month: Optional[str] = None   # checked by the router, with a French message


class EnvelopeAmountIn(BaseModel):
    amount_cents: int = Field(ge=0)


class EnvelopeCategoryOut(BaseModel):
    """One category of an envelope, read like the envelope itself."""
    category_id: int
    amount_cents: Optional[int]       # None: no amount of its own
    planned_cents: int                # « Planifier » entries of the month: a note, in no amount
    realised_cents: int
    typical_cents: Optional[int]
    average_cents: Optional[int]
    last_month_cents: Optional[int]


class PlannedEntryOut(BaseModel):
    """A « Planifier » entry of the month shown, behind `planned_cents`."""
    id: int
    category_id: int
    amount_cents: int


class EnvelopeLineOut(BaseModel):
    """A sub-line: a planned amount, nothing realised (it has no category)."""
    id: Optional[int]
    name: str
    amount_cents: int


class CategoryStatsOut(BaseModel):
    """What a category did on this account, to choose its amount knowingly."""
    category_id: int
    typical_cents: Optional[int]
    average_cents: Optional[int]
    last_month_cents: Optional[int]


class EnvelopeOut(BaseModel):
    id: Optional[int]                 # None in a proposal (nothing saved yet)
    name: str
    kind: EnvelopeKind
    category_ids: List[int]
    amount_cents: int                 # in force for the month shown — a target only when `in_force`
    # The month has a target. False before the plan's start or before its first
    # amount: the screens say so instead of comparing with anything, and
    # `amount_cents` is then only the amount saved at that time (0 before the
    # first one) — what the editor starts from, and what saving compares with.
    in_force: bool
    detailed: bool                    # the amount is the sum of its lines (categories and sub-lines)
    categories: List[EnvelopeCategoryOut]
    lines: List[EnvelopeLineOut]      # sub-lines that are not categories
    note: Optional[str]
    # « Planifier » entries of that month in its categories. A note: the month
    # is compared with `amount_cents` alone.
    planned_cents: int
    planned: List[PlannedEntryOut]
    realised_cents: int
    # From the last 12 full months of this account (None without any).
    typical_cents: Optional[int]
    average_cents: Optional[int]
    last_month_cents: Optional[int]
    # « Imprévus » only: provision and spending cumulated since January.
    ytd_provision_cents: Optional[int] = None
    ytd_realised_cents: Optional[int] = None


class BudgetPlanOut(BaseModel):
    account_id: int
    currency: str
    month: str
    exists: bool                      # false: no plan saved yet for this account
    note: Optional[str]               # about the plan as a whole
    start_month: Optional[str] = None # in force from that month; None: from its first amount
    first_month: Optional[str] = None # the account's first transaction: the earliest start offered
    envelopes: List[EnvelopeOut]
    # What no envelope covers: unassigned categories and uncategorised rows.
    outside_spent_cents: int
    outside_received_cents: int
    outside_category_ids: List[int]
    # Expenses marked unplanned this month (also the realised of the provision, when there is one).
    unplanned_cents: int


class EvolutionCell(BaseModel):
    month: str
    realised_cents: int
    target_cents: Optional[int]       # None: no plan for this row in that month


class EvolutionRow(BaseModel):
    key: str                          # "envelope-<id>" | "unplanned" | "outside_spent" | "outside_received" | "remainder"
    name: str
    kind: str                         # an envelope kind, or "outside" / "remainder"
    reference_cents: Optional[int]    # today's amount, drawn as the dashed line
    cells: List[EvolutionCell]
    # An envelope's categories: what its cells add up, so a click can list the
    # transactions (membership is not versioned — every month reads today's).
    # Empty for the provision (it holds the marked expenses) and the other rows.
    category_ids: List[int] = []


class BudgetEvolutionOut(BaseModel):
    account_id: int
    currency: str
    months: List[str]
    current_month: str
    rows: List[EvolutionRow]
    start_month: Optional[str] = None  # months before it are not shown: the plan was not in force


class UnplannedSuggestion(BaseModel):
    id: int
    date: date
    description: str
    amount_cents: int
    category_id: Optional[int]
    typical_cents: int                # a typical month of that category on this account
    envelope_name: Optional[str]


# ── TransactionMeta ───────────────────────────────────────────────────────────

class TransactionMeta(BaseModel):
    available_months: List[str]
    available_banks: List[str]


class UncategorizedGroup(BaseModel):
    """Uncategorised transactions sharing a label, to classify in one go."""
    description: str          # cleaned-up keyword, for display
    rule_pattern: str         # fragment present in every real label (for a rule)
    occurrences: int
    total_cents: int
    currency: str
    is_debit: bool
    last_date: date
    transaction_ids: List[int]
    # The accounts the group's rows live in: a category bound to one account can
    # only be offered when every row is in that account.
    account_ids: List[int]


class SimilarUncategorized(BaseModel):
    """The other uncategorised transactions carrying the same label as one row."""
    description: str
    rule_pattern: str
    count: int
    transaction_ids: List[int]


# ── Upload ────────────────────────────────────────────────────────────────────

class DetectResponse(BaseModel):
    profile: Optional[BankProfileOut]
    preview: List[dict]
    filename: str

class ConfirmRequest(BaseModel):
    account_id: int
    profile_id: Optional[int] = None
    column_mapping: Optional[dict] = None
    date_format: Optional[str] = None
    encoding: Optional[str] = None
    delimiter: Optional[str] = None

class ConfirmResponse(BaseModel):
    imported: int
    skipped: int          # duplicates that were not re-imported
    total: int
    categorized: int = 0
    # Rows the parser could not read at all (malformed line, unreadable date/amount).
    # Distinct from `skipped`, which counts successfully-parsed duplicates.
    unparsed: dict = {}
    # The import just made, so it can be undone at once (None: nothing was imported).
    batch_id: Optional[int] = None


class ImportBatchOut(BaseModel):
    """One import, as Transactions → Imports lists it: what is left of it now."""
    id: int
    filename: Optional[str] = None
    created_at: datetime            # UTC
    account_id: int
    account_name: str
    account_bank: Optional[str] = None
    account_currency: str
    transactions: int               # rows of this import still there
    categorized: int
    edited: int                     # changed by hand since: a chosen category, « vérifié », a corrected field


class ImportBatchList(BaseModel):
    items: List[ImportBatchOut]
    total: int


class UndoImportOut(BaseModel):
    removed: int                    # transactions taken out
    unpaired: int                   # transfers elsewhere that had been paired with one of them


# ── Holdings ─────────────────────────────────────────────────────────────────

class HoldingCreate(BaseModel):
    ticker: str
    name: str
    quantity: float
    cost_basis_cents: Optional[int] = None      # None = unknown: no gain is shown
    currency: str = "USD"
    asset_type: str = "stock"
    added_date: Optional[date] = None
    notes: Optional[str] = None

class HoldingUpdate(BaseModel):
    name: Optional[str] = None
    ticker: Optional[str] = None
    isin: Optional[str] = None
    quantity: Optional[float] = None
    cost_basis_cents: Optional[int] = None
    currency: Optional[str] = None
    asset_type: Optional[str] = None
    added_date: Optional[date] = None
    notes: Optional[str] = None
    price_locked: Optional[bool] = None
    ref_price_cents: Optional[int] = None

class HoldingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    ticker: str
    name: str
    quantity: float
    cost_basis_cents: Optional[int] = None
    currency: str
    asset_type: str
    added_date: Optional[date] = None
    notes: Optional[str] = None
    price_locked: bool = False
    sync_source: Optional[str] = None
    current_price_cents: Optional[int] = None
    current_value_cents: Optional[int] = None
    gain_cents: Optional[int] = None
    gain_pct: Optional[float] = None
    price_currency: Optional[str] = None
    price_fetched_at: Optional[str] = None


# ── Holdings Import ──────────────────────────────────────────────────────────

class ParsedHoldingPreview(BaseModel):
    ticker: str
    name: str
    quantity: float
    cost_basis_cents: int
    currency: str
    asset_type: str
    last_price_cents: Optional[int] = None
    isin: Optional[str] = None
    is_duplicate: bool = False
    existing_holding_id: Optional[int] = None
    existing_quantity: Optional[float] = None
    existing_cost_basis_cents: Optional[int] = None

class HoldingsImportPreviewResponse(BaseModel):
    format: str
    holdings: List[ParsedHoldingPreview]
    total: int
    duplicates: int

class HoldingImportItem(BaseModel):
    ticker: str
    name: str
    quantity: float
    cost_basis_cents: int
    currency: str
    asset_type: str
    last_price_cents: Optional[int] = None
    isin: Optional[str] = None
    duplicate_action: str = "skip"  # "skip" | "replace" | "merge"

class HoldingsImportConfirmRequest(BaseModel):
    account_id: int
    holdings: List[HoldingImportItem]

class HoldingsImportConfirmResponse(BaseModel):
    created: int
    updated: int
    skipped: int


# ── Binance sync ─────────────────────────────────────────────────────────────

class BinanceLine(BaseModel):
    asset: str
    name: str
    is_cash: bool
    quantity: float
    previous_quantity: Optional[float] = None
    price_cents: Optional[float] = None     # one unit, in euros — a fraction of a cent for small coins
    value_cents: Optional[int] = None       # in euros
    status: Literal["new", "updated", "unchanged", "removed"]
    review_cost: bool                       # bought more since the PRU was typed


class BinanceWallet(BaseModel):
    name: str
    value_cents: int


class BinanceSyncPreview(BaseModel):
    account_id: int
    lines: List[BinanceLine]
    total_cents: int
    small_count: int        # coins worth less than 1 €, not made positions
    small_cents: int
    unpriced: List[str]     # coins Binance gives no euro price for
    unread_wallets: List[BinanceWallet]


class BinanceSyncResult(BinanceSyncPreview):
    created: int
    updated: int
    removed: int


# ── Salaire & impôts ─────────────────────────────────────────────────────────

PayslipKind = Literal["gross", "social", "pension", "tax", "deduction", "addition", "retained", "released", "info"]


class PayrollSituationIn(BaseModel):
    from_year: int = Field(ge=1990, le=2100)
    pack: str
    params: Dict[str, Any] = {}


class PayrollSituationOut(BaseModel):
    id: int
    from_year: int
    pack: str
    params: Dict[str, Any]
    summary: str                       # « Zurich · impôt à la source · A0N »


class EmployerIn(BaseModel):
    name: str
    currency: str
    account_id: Optional[int] = None
    label_hint: Optional[str] = None


class EmployerOut(BaseModel):
    id: int
    name: str
    currency: str
    account_id: Optional[int]
    label_hint: Optional[str]
    payslip_count: int


class PayslipLineIn(BaseModel):
    label: str
    kind: PayslipKind
    amount_cents: int = Field(ge=0)
    base_cents: Optional[int] = Field(default=None, ge=0)
    rate_bp: Optional[int] = Field(default=None, ge=0)
    employer_cents: Optional[int] = Field(default=None, ge=0)


class PayslipLineOut(PayslipLineIn):
    id: int
    # The type the situation's vocabulary gives this label, when it gives one:
    # a line saved otherwise (classified before the vocabulary knew it) can be pointed out.
    vocab_kind: Optional[PayslipKind] = None


class PayslipFigures(BaseModel):
    gross_cents: int = Field(ge=0)
    employee_contributions_cents: int = Field(ge=0)
    employer_contributions_cents: Optional[int] = Field(default=None, ge=0)
    taxable_cents: Optional[int] = Field(default=None, ge=0)
    withholding_cents: int = Field(ge=0)
    withholding_rate_bp: Optional[int] = Field(default=None, ge=0)
    net_paid_cents: int = Field(ge=0)


class PayslipIn(PayslipFigures):
    employer_id: int
    period: str                        # "YYYY-MM"
    pay_date: Optional[date] = None
    note: Optional[str] = None
    lines: List[PayslipLineIn] = []
    replace: bool = False              # overwrite the employer's payslip of that month


class DepositOut(BaseModel):
    status: Literal["paid", "gap", "missing", "no_account", "other_currency"]
    transaction_id: Optional[int]
    date: Optional[date]
    amount_cents: Optional[int]
    description: Optional[str]
    difference_cents: int


class PayslipOut(PayslipFigures):
    id: int
    employer_id: int
    period: str
    pay_date: Optional[date]
    currency: str
    source: str
    document_id: Optional[int]
    note: Optional[str]
    lines: List[PayslipLineOut]
    deposit: DepositOut


class ProposalLineOut(BaseModel):
    label: str
    key: str
    kind: Optional[PayslipKind]        # None: « à classer »
    amount_cents: int
    base_cents: Optional[int]
    rate_bp: Optional[int]
    employer_cents: Optional[int]
    negative: bool                     # printed with a minus: a hint, not a kind


class PayslipReadOut(BaseModel):
    """What a PDF gave — a proposal for the review, nothing saved."""
    filename: str
    sha256: str
    error: Optional[str]               # not a readable PDF, too large, protected…
    duplicate_payslip_id: Optional[int]  # this very file is already a payslip
    # The employer whose name the PDF prints (else the one asked for); its rules read the lines.
    employer_id: Optional[int]
    pack: str
    period: Optional[str]
    pay_date: Optional[date]
    lines: List[ProposalLineOut]
    totals: Dict[str, int]
    figures: Optional[Dict[str, Any]]
    checks: Dict[str, Any]


class PayslipLabelRuleOut(BaseModel):
    employer_id: int
    label_key: str
    kind: PayslipKind



class PayrollFxRateOut(BaseModel):
    currency: str
    period: str                 # "YYYY-MM"
    rate: Optional[float]       # null: no rate found — that month is left out of the totals


class PayrollFxOut(BaseModel):
    """Rates to show payslips of several currencies in one (`GET /payroll/fx`)."""
    to: str
    rates: List[PayrollFxRateOut]
