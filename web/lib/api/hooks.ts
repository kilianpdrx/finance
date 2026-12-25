"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useQueries, useMutation, useQueryClient } from "@tanstack/react-query";
import { api, unwrap } from "./client";
import type { components } from "./schema";
import type { BudgetPlan, BudgetEvolution, CategoryStats, EnvelopeIn, UnplannedSuggestion } from "@/lib/budget-plan";
import { useDateRangeStore, useSelectedAccountsStore, useProfileUnlockStore } from "../stores";
import { DEFAULT_CURRENCY } from "../format";

// ── Types (re-exported from generated schema) ─────────────────────────────────
export type Account = components["schemas"]["AccountOut"];
export type AccountCreate = components["schemas"]["AccountCreate"];
export type AccountUpdate = components["schemas"]["AccountUpdate"];
export type Transaction = components["schemas"]["TransactionOut"];
export type TransactionCreate = components["schemas"]["TransactionCreateManual"];
export type TransactionUpdate = components["schemas"]["TransactionUpdate"];
export type Category = components["schemas"]["CategoryOut"];
export type CategoryCreate = components["schemas"]["CategoryCreate"];
export type CategoryUpdate = components["schemas"]["CategoryUpdate"];
export type CategoryRule = components["schemas"]["CategoryRuleOut"];
export type CategoryRuleCreate = components["schemas"]["CategoryRuleCreate"];
export type RuleCondition = components["schemas"]["RuleCondition"];
export type AnalyticsSummary = components["schemas"]["AnalyticsSummary"];
export type CashFlowMonth = components["schemas"]["CashFlowMonth"];
export type CategoryBreakdown = components["schemas"]["CategoryBreakdown"];
export type RecurringTransaction = components["schemas"]["RecurringTransaction"];
export type ImportBatch = components["schemas"]["ImportBatchOut"];
export type BudgetFullResponse = components["schemas"]["BudgetFullResponse"];
export type BudgetTableRow = components["schemas"]["BudgetTableRow"];
export type BankProfile = components["schemas"]["BankProfileOut"];
export type Snapshot = components["schemas"]["AccountBalanceSnapshotOut"];

export type NetWorthPoint = { month: string; total: number } & Record<string, number | string>;
export interface SpendingTrend {
  category_id: number | null;
  category_name: string;
  category_color: string;
  category_account_id: number | null;
  /** One point per bucket: `period` is `YYYY-MM`, or `YYYY-MM-DD` with `granularity: "day"`. */
  series: { period: string; amount_cents: number }[];
}
export interface HoldingOut {
  id: number;
  account_id: number;
  ticker: string;
  isin: string | null;
  name: string;
  quantity: number;
  /** Null = unknown (a coin synced from Kraken before a PRU is typed): no gain. */
  cost_basis_cents: number | null;
  currency: string;
  asset_type: string;
  added_date: string | null;
  notes: string | null;
  price_locked: boolean;
  /** "kraken" = kept up to date by the Kraken sync and priced from Kraken. */
  sync_source: string | null;
  /** One unit, in cents — a fraction of a cent for a coin worth less. */
  current_price_cents: number | null;
  current_value_cents: number | null;
  gain_cents: number | null;
  gain_pct: number | null;
  price_currency: string | null;
  price_fetched_at: string | null;
  value_in_account_ccy_cents: number | null;
  price_status: "ok" | "fallback" | "mismatch" | "missing" | "cash";
  // Dividend fields
  dividend_yield: number | null;
  yield_on_cost: number | null;
  est_annual_income_cents: number | null;
  ex_dividend_date: string | null;
  payout_ratio: number | null;
  dividend_growth_rate: number | null;
  frequency: string | null;
  sector: string | null;
  industry: string | null;
  dividend_date: string | null;
}
export interface InvestmentAccount {
  id: number;
  name: string;
  bank_name: string;
  currency: string;
  color: string;
  current_value_cents: number | null;
  first_value_cents: number | null;
  total_contributions_cents: number;
  money_added_cents: number;
  pct_from_start: number | null;
  pct_from_last_month: number | null;
  change_from_start_cents: number | null;
  change_from_last_month_cents: number | null;
  perf_pct_from_start: number | null;
  perf_pct_from_last_month: number | null;
  perf_from_start_cents: number | null;
  perf_from_last_month_cents: number | null;
  monthly: { id: number; date: string; month: string; amount_cents: number; contribution_cents: number; currency: string; notes: string | null }[];
  has_holdings: boolean;
  holdings: HoldingOut[];
  holdings_value_cents: number | null;
  holdings_cost_basis_cents: number | null;
  /** Gain over the positions whose cost is known. */
  holdings_gain_cents: number | null;
  holdings_gain_pct: number | null;
  /** Positions left out of the gain because their cost is unknown. */
  holdings_without_cost: number;
  allocation_by_type: Record<string, number> | null;
  est_annual_div_cents: number | null;
  avg_dividend_yield: number | null;
}
export interface InvestmentSeriesPoint {
  month: string;
  total_cents: number;
  [accountName: string]: unknown;
}

export interface AnalyticsQuery {
  date_from?: string | null;
  date_to?: string | null;
  account_ids?: string | null;
  income?: boolean;   // by-category / spending-trends: true = revenus, false = dépenses
  granularity?: "month" | "day";   // spending-trends only
  /** Forces the target currency — only the per-account rows of a selection pass
   *  it, to stay in the selection's currency (backend `scope_currency`). */
  currency?: string;
}

export interface TransactionFilters {
  account_id?: number | null;
  category_id?: number | null;
  uncategorized?: boolean | null;
  categorized?: boolean | null;
  date_from?: string | null;
  date_to?: string | null;
  search?: string | null;
  is_debit?: boolean | null;
  is_internal_transfer?: boolean | null;
  bank_name?: string | null;
  month?: string | null;
  import_batch_id?: number | null;
  sort_by?: "date" | "amount" | "description" | "category" | "account";
  category_source?: "rule" | "manual" | null;   // classified by a rule, or chosen by hand
  contradicts_rule?: boolean | null;            // chosen by hand, and the rules say otherwise
  sort_dir?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

// ── Shared analytics context ──────────────────────────────────────────────────
export function useAnalyticsContext() {
  const { dateFrom, dateTo } = useDateRangeStore();
  const { selectedAccountIds } = useSelectedAccountsStore();
  const { data: accounts = [], isSuccess: accountsLoaded } = useAccounts();
  const baseCurrency = useBaseCurrency();
  const accountIds = selectedAccountIds ? selectedAccountIds.join(",") : undefined;
  const scope = useAnalyticsCurrency(accountIds);

  const query: AnalyticsQuery = {
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
    account_ids: accountIds,
  };
  // `accountsLoaded` distinguishes "you genuinely have no accounts" from "we
  // couldn't reach the backend" — without it a failed fetch looks like an empty
  // account list and the app shows first-run onboarding to an existing user.
  return {
    query, currency: scope ?? baseCurrency, scopeCurrency: scope,
    accounts, accountsLoaded, selectedAccountIds,
  };
}

/** The currency the API gives these accounts' analytics in — their own when
 *  they share one, else the base currency (`scope_currency`). Asked, never
 *  derived here. Undefined while loading. */
export function useAnalyticsCurrency(accountIds: string | null | undefined): string | undefined {
  const { data } = useQuery({
    queryKey: ["analytics", "currency", accountIds ?? null],
    queryFn: () => unwrap(api.GET("/api/analytics/currency", { params: { query: { account_ids: accountIds ?? undefined } } })),
  });
  return data?.currency;
}

/** Polls the backend so the shell can tell the user the server is unreachable
 *  instead of every page silently rendering as "empty".
 *
 *  Deliberately plain React rather than TanStack Query: this is the one signal
 *  that must NEVER be suppressed, and Query's networkMode can park a failing
 *  request in fetchStatus "paused" — it then never reports an error and the
 *  banner would stay hidden exactly when it's needed. A bare fetch loop has no
 *  such semantics. Polls every 5s while down, every 30s while healthy.
 */
export function useBackendHealth() {
  const [reachable, setReachable] = useState<boolean | null>(null);
  const [checking, setChecking] = useState(false);
  const qc = useQueryClient();
  const wasDown = useRef(false);

  const check = useCallback(async () => {
    setChecking(true);
    try {
      const r = await fetch("/api/health", { cache: "no-store" });
      setReachable(r.ok);
      // Coming back from an outage: every query that failed while the server was
      // down is sitting on stale/empty data. Refetch everything so the app
      // repopulates itself instead of showing zeros until the user reloads.
      if (r.ok && wasDown.current) qc.invalidateQueries();
      wasDown.current = !r.ok;
      return r.ok;
    } catch {
      setReachable(false);
      wasDown.current = true;
      return false;
    } finally {
      setChecking(false);
    }
  }, [qc]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const loop = async () => {
      const ok = await check();
      if (cancelled) return;
      timer = setTimeout(loop, ok ? 30_000 : 5_000);
    };
    loop();
    const onFocus = () => { void check(); };
    window.addEventListener("focus", onFocus);
    return () => { cancelled = true; clearTimeout(timer); window.removeEventListener("focus", onFocus); };
  }, [check]);

  // `null` = first check still in flight; don't flash the banner on startup.
  return { isError: reachable === false, isFetching: checking, refetch: check };
}

// ── Queries ───────────────────────────────────────────────────────────────────
export function useAccounts() {
  return useQuery({ queryKey: ["accounts"], queryFn: () => unwrap(api.GET("/api/accounts")), staleTime: 60_000 });
}
/** Active AND closed accounts. Use where history must stay attributable (the
 *  transactions filter, the Comptes page); pickers should use useAccounts(). */
export function useAllAccounts() {
  return useQuery({
    queryKey: ["accounts", "all"],
    queryFn: () => unwrap(api.GET("/api/accounts", { params: { query: { include_inactive: true } } })),
    staleTime: 60_000,
  });
}
export function useCategories() {
  return useQuery({ queryKey: ["categories"], queryFn: () => unwrap(api.GET("/api/categories")), staleTime: 60_000 });
}
export interface ArchiveSuggestion { category_id: number; name: string; last_activity: string | null; months_inactive: number | null; }
export function useArchiveSuggestions() {
  return useQuery({
    queryKey: ["categories", "archive-suggestions"],
    queryFn: () => unwrap(api.GET("/api/categories/archive-suggestions")) as Promise<ArchiveSuggestion[]>,
    staleTime: 60_000,
  });
}
export function useSummary(query: AnalyticsQuery) {
  return useQuery({ queryKey: ["analytics", "summary", query], queryFn: () => unwrap(api.GET("/api/analytics/summary", { params: { query } })) });
}
export function useCashFlow(query: AnalyticsQuery) {
  return useQuery({ queryKey: ["analytics", "cash-flow", query], queryFn: () => unwrap(api.GET("/api/analytics/cash-flow", { params: { query } })) });
}
export function useByCategory(query: AnalyticsQuery) {
  return useQuery({ queryKey: ["analytics", "by-category", query], queryFn: () => unwrap(api.GET("/api/analytics/by-category", { params: { query } })) });
}
export function useNetWorth(query: AnalyticsQuery) {
  return useQuery({ queryKey: ["analytics", "net-worth", query], queryFn: () => unwrap(api.GET("/api/analytics/net-worth", { params: { query } })) as Promise<NetWorthPoint[]> });
}
/** The « Patrimoine » amount against the end of last month: as of today, like that
 *  amount, whatever the period on screen — hence no dates in the key. */
export function useNetWorthChange(accountIds: string | null | undefined) {
  const query = { account_ids: accountIds ?? undefined };
  return useQuery({ queryKey: ["analytics", "net-worth-change", query], queryFn: () => unwrap(api.GET("/api/analytics/net-worth-change", { params: { query } })) });
}

/** By-category breakdown fetched once per account (for the per-account donut row).
 *  Reuses the existing /by-category endpoint; one parallel query per account id. */
export function useByCategoryPerAccount(query: AnalyticsQuery, accountIds: number[], currency: string | undefined) {
  // Each account in the selection's currency, so the rows sit side by side.
  const results = useQueries({
    queries: accountIds.map((id) => ({
      queryKey: ["analytics", "by-category", { ...query, account_ids: String(id), currency }],
      enabled: currency != null,
      queryFn: () => unwrap(api.GET("/api/analytics/by-category", { params: { query: { ...query, account_ids: String(id), currency } } })) as Promise<CategoryBreakdown[]>,
    })),
  });
  return accountIds.map((id, i) => ({ accountId: id, data: results[i]?.data ?? [], isLoading: results[i]?.isLoading ?? false }));
}

/** Cash-flow fetched once per account (for the per-account flux charts). */
export function useCashFlowPerAccount(query: AnalyticsQuery, accountIds: number[], currency: string | undefined) {
  // Each account in the selection's currency, so the rows sit side by side.
  const results = useQueries({
    queries: accountIds.map((id) => ({
      queryKey: ["analytics", "cash-flow", { ...query, account_ids: String(id), currency }],
      enabled: currency != null,
      queryFn: () => unwrap(api.GET("/api/analytics/cash-flow", { params: { query: { ...query, account_ids: String(id), currency } } })) as Promise<CashFlowMonth[]>,
    })),
  });
  return accountIds.map((id, i) => ({ accountId: id, data: results[i]?.data ?? [], isLoading: results[i]?.isLoading ?? false }));
}
export function useSpendingTrends(query: AnalyticsQuery, enabled = true) {
  return useQuery({ queryKey: ["analytics", "spending-trends", query], enabled, queryFn: () => unwrap(api.GET("/api/analytics/spending-trends", { params: { query } })) as Promise<SpendingTrend[]> });
}
// Both recurring lists show one direction at a time (expenses, or income).
export function useRecurring(accountIds?: string | null, income = false, enabled = true) {
  return useQuery({ queryKey: ["analytics", "recurring", accountIds, income], enabled, queryFn: () => unwrap(api.GET("/api/analytics/recurring", { params: { query: { account_ids: accountIds ?? undefined, income } } })) });
}
export function useRecurringUncovered(accountIds?: string | null, income = false, enabled = true) {
  return useQuery({ queryKey: ["analytics", "recurring-uncovered", accountIds, income], enabled, queryFn: () => unwrap(api.GET("/api/analytics/recurring-uncovered", { params: { query: { account_ids: accountIds ?? undefined, income } } })) as Promise<RecurringTransaction[]> });
}
/** Transactions → Imports: one item per import, most recent first, with what is
 *  left of it (rows still there, categorised, changed by hand since). */
export function useImportBatches(accountIds?: string | null, limit = 20, enabled = true) {
  return useQuery({
    queryKey: ["import-batches", accountIds, limit], enabled,
    queryFn: () => unwrap(api.GET("/api/upload/batches", { params: { query: { account_ids: accountIds ?? undefined, limit } } })),
  });
}
/** Undo one import: its transactions go; the file can be imported again. */
export function useUndoImport() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (batchId: number) => unwrap(api.DELETE("/api/upload/batches/{batch_id}", { params: { path: { batch_id: batchId } } })),
    onSuccess: () => invalidate("import-batches", "transactions", "analytics", "budget-full", "budget-plan", "accounts", "payroll"),
  });
}
export function useBudgetFull(year: number | undefined, accountIds?: string | null) {
  return useQuery({
    queryKey: ["budget-full", year, accountIds],
    queryFn: () => unwrap(api.GET("/api/analytics/budget-full", { params: { query: { year, account_ids: accountIds ?? undefined } } })),
  });
}
export function useTransactions(filters: TransactionFilters) {
  const query = Object.fromEntries(Object.entries(filters).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  return useQuery({ queryKey: ["transactions", filters], queryFn: () => unwrap(api.GET("/api/transactions", { params: { query } })) });
}
export function useTransactionMeta() {
  return useQuery({ queryKey: ["transactions", "meta"], queryFn: () => unwrap(api.GET("/api/transactions/meta")), staleTime: 60_000 });
}
export function useTransactionCount(filters: TransactionFilters) {
  // Same filters as the list, minus pagination and order, for a real total count.
  const { limit: _l, offset: _o, sort_by: _sb, sort_dir: _sd, ...rest } = filters;
  const query = Object.fromEntries(Object.entries(rest).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  return useQuery({
    queryKey: ["transactions", "count", rest],
    queryFn: () => unwrap(api.GET("/api/transactions/count", { params: { query } })) as Promise<{ total: number }>,
  });
}
export interface TransactionStats { total: number; categorized: number; uncategorized: number; transfers: number; }
export function useTransactionStats(filters: TransactionFilters) {
  // Base filters only — the categorized/uncategorized/transfer toggles are the
  // dimensions being counted, so they're excluded to keep counts stable.
  const { limit: _l, offset: _o, sort_by: _sb, sort_dir: _sd, category_id: _c, uncategorized: _u, categorized: _cz, is_internal_transfer: _t, category_source: _cs, contradicts_rule: _cr, ...rest } = filters;
  const query = Object.fromEntries(Object.entries(rest).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  return useQuery({
    queryKey: ["transactions", "stats", rest],
    queryFn: () => unwrap(api.GET("/api/transactions/stats", { params: { query } })) as Promise<TransactionStats>,
  });
}
/** Fetch all transaction ids matching the given filters (for "select all across
 *  pages"). One-shot on demand rather than a standing query. */
export async function fetchTransactionIds(filters: TransactionFilters): Promise<number[]> {
  const { limit: _l, offset: _o, sort_by: _sb, sort_dir: _sd, ...rest } = filters;
  const query = Object.fromEntries(Object.entries(rest).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  const res = (await unwrap(api.GET("/api/transactions/ids", { params: { query } }))) as { ids: number[] };
  return res.ids;
}

// ── Classify by label ─────────────────────────────────────────────────────────
export type UncategorizedGroup = components["schemas"]["UncategorizedGroup"];
export type SimilarUncategorized = components["schemas"]["SimilarUncategorized"];

/** Uncategorised transactions grouped by label, most frequent first. */
export function useUncategorizedGroups(enabled = true) {
  return useQuery({
    queryKey: ["transactions", "uncategorized-groups"],
    enabled,
    queryFn: () => unwrap(api.GET("/api/transactions/uncategorized-groups")) as Promise<UncategorizedGroup[]>,
  });
}
/** The other uncategorised transactions sharing this one's label — asked right
 *  after it was given `categoryId`, to offer classifying them too. */
export async function fetchSimilarUncategorized(transactionId: number, categoryId: number): Promise<SimilarUncategorized> {
  return (await unwrap(api.GET("/api/transactions/{transaction_id}/similar-uncategorized", {
    params: { path: { transaction_id: transactionId }, query: { category_id: categoryId } },
  }))) as SimilarUncategorized;
}

export function useAllRules() {
  return useQuery({ queryKey: ["rules"], queryFn: () => unwrap(api.GET("/api/categories/rules/all")) });
}
export function useBankProfiles() {

  return useQuery({ queryKey: ["bank-profiles"], queryFn: () => unwrap(api.GET("/api/bank-profiles")) });
}
export function useSnapshots(accountId: number | null) {
  return useQuery({
    queryKey: ["snapshots", accountId],
    enabled: accountId != null,
    queryFn: () => unwrap(api.GET("/api/accounts/{account_id}/snapshots", { params: { path: { account_id: accountId! } } })),
  });
}
export function useInvestmentAccounts() {
  return useQuery({ queryKey: ["investments", "accounts"], queryFn: () => unwrap(api.GET("/api/investments/accounts")) as Promise<InvestmentAccount[]> });
}
export function useInvestmentTotalSeries() {
  return useQuery({ queryKey: ["investments", "total-series"], queryFn: () => unwrap(api.GET("/api/investments/total-series")) as Promise<InvestmentSeriesPoint[]> });
}

export interface DividendCalendarItem {
  ticker: string;
  name: string;
  amount_cents: number;
  currency: string;
  sector: string | null;
}
export interface DividendCalendarMonth {
  month: string;
  total_cents: number;
  items: DividendCalendarItem[];
}
export interface DividendCalendarResponse {
  monthly: DividendCalendarMonth[];
  by_sector: { sector: string; est_annual_cents: number }[];
}
export function useDividendCalendar(months = 12) {
  return useQuery({
    queryKey: ["investments", "dividend-calendar", months],
    queryFn: async () => {
      const res = await fetch(`/api/investments/dividend-calendar?months=${months}`);
      if (!res.ok) throw new Error("Failed to fetch dividend calendar");
      return res.json() as Promise<DividendCalendarResponse>;
    },
  });
}
/** Which build is running (stamped into the image by CI, or passed by the desktop
 *  app). `is_container` / `is_desktop` tell the UI whether updating means
 *  relaunching, installing the new version or restarting start.sh — and whether
 *  « Quitter » has a meaning (the desktop app closes with its window);
 *  `data_copied_at` is set when the data is a copy made by dev-data.sh. */
export function useAppVersion() {
  return useQuery({
    queryKey: ["system", "version"],
    queryFn: async () => {
      const res = await fetch("/api/system/version");
      if (!res.ok) throw new Error("Failed to fetch version");
      return res.json() as Promise<{ version: string; is_container: boolean; is_desktop?: boolean; data_copied_at?: string | null }>;
    },
    staleTime: Infinity,
  });
}

export function useSettings() {
  return useQuery({
    queryKey: ["settings"],
    queryFn: async () => {
      const res = await fetch("/api/settings");
      if (!res.ok) throw new Error("Failed to fetch settings");
      return res.json() as Promise<Record<string, string>>;
    },
    staleTime: 300_000,
  });
}
export function useBaseCurrency() {
  const { data } = useSettings();
  return data?.base_currency ?? DEFAULT_CURRENCY;
}

// ── Mutations ─────────────────────────────────────────────────────────────────
function useInvalidate() {
  const qc = useQueryClient();
  return (...keys: string[]) => keys.forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
}

/** What permanently deleting an account would take with it. */
export interface AccountDeletionSummary {
  name: string; is_active: boolean;
  transactions: number; snapshots: number; holdings: number; imports: number; rules: number; budget_entries: number;
}
/** One-shot, on demand: asked only when the confirmation is about to open. */
export function fetchAccountDeletionSummary(id: number): Promise<AccountDeletionSummary> {
  return unwrap(api.GET("/api/accounts/{account_id}/deletion-summary", { params: { path: { account_id: id } } })) as Promise<AccountDeletionSummary>;
}

export function useAccountMutations() {
  const invalidate = useInvalidate();
  const qc = useQueryClient();
  // "settings": a profile's first account sets its base currency.
  const onSuccess = () => invalidate("accounts", "analytics", "investments", "snapshots", "loans", "settings");
  return {
    // Permanent deletion of a CLOSED account, with everything in it. It reaches
    // transactions, rules, categories, budget, goals…: refetch everything.
    purge: useMutation({
      mutationFn: (id: number) => unwrap(api.DELETE("/api/accounts/{account_id}", { params: { path: { account_id: id }, query: { permanent: true } } })),
      onSuccess: () => qc.invalidateQueries(),
    }),
    create: useMutation({ mutationFn: (body: AccountCreate) => unwrap(api.POST("/api/accounts", { body })), onSuccess }),
    update: useMutation({ mutationFn: ({ id, body }: { id: number; body: AccountUpdate }) => unwrap(api.PUT("/api/accounts/{account_id}", { params: { path: { account_id: id } }, body })), onSuccess }),
    remove: useMutation({ mutationFn: (id: number) => api.DELETE("/api/accounts/{account_id}", { params: { path: { account_id: id } } }), onSuccess }),
  };
}

export function useTransactionMutations() {
  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("transactions", "analytics", "budget-full", "budget-plan");
  return {
    create: useMutation({ mutationFn: (body: TransactionCreate) => unwrap(api.POST("/api/transactions", { body })), onSuccess }),
    update: useMutation({ mutationFn: ({ id, body }: { id: number; body: TransactionUpdate }) => unwrap(api.PUT("/api/transactions/{transaction_id}", { params: { path: { transaction_id: id } }, body })), onSuccess }),
    remove: useMutation({ mutationFn: (id: number) => api.DELETE("/api/transactions/{transaction_id}", { params: { path: { transaction_id: id } } }), onSuccess }),
    bulkDelete: useMutation({ mutationFn: (ids: number[]) => unwrap(api.POST("/api/transactions/bulk-delete", { body: { ids } })), onSuccess }),
    // `only_uncategorized`: fill the rows that have no category, never overwrite one.
    bulkCategory: useMutation({ mutationFn: ({ ids, category_id, only_uncategorized = false }: { ids: number[]; category_id: number | null; only_uncategorized?: boolean }) => unwrap(api.POST("/api/transactions/bulk-update-category", { body: { ids, category_id, only_uncategorized } })) as Promise<{ updated: number }>, onSuccess }),
    bulkReviewed: useMutation({ mutationFn: ({ ids, value }: { ids: number[]; value: boolean }) => unwrap(api.POST("/api/transactions/bulk-update-reviewed", { body: { ids, is_manually_reviewed: value } })), onSuccess }),
    bulkTransfer: useMutation({ mutationFn: ({ ids, value }: { ids: number[]; value: boolean }) => unwrap(api.POST("/api/transactions/bulk-update-transfer", { body: { ids, is_internal_transfer: value } })), onSuccess }),
    detectTransfers: useMutation({ mutationFn: () => unwrap(api.POST("/api/transactions/detect-transfers", { params: { query: { max_days: 3 } } })), onSuccess }),
    // « ≠ règle » → « Suivre la règle »: the category the rules agree on replaces the hand label.
    applyRules: useMutation({ mutationFn: (id: number) => unwrap(api.POST("/api/transactions/{transaction_id}/apply-rules", { params: { path: { transaction_id: id } } })), onSuccess }),
  };
}

export function useCategoryMutations() {
  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("categories", "transactions", "analytics", "budget-full", "rules", "budget-plan");
  return {
    create: useMutation({ mutationFn: (body: CategoryCreate) => unwrap(api.POST("/api/categories", { body })), onSuccess }),
    update: useMutation({ mutationFn: ({ id, body }: { id: number; body: CategoryUpdate }) => unwrap(api.PUT("/api/categories/{category_id}", { params: { path: { category_id: id } }, body })), onSuccess }),
    remove: useMutation({ mutationFn: ({ id, replaceWithId }: { id: number; replaceWithId?: number }) => api.DELETE("/api/categories/{category_id}", { params: { path: { category_id: id }, query: { replace_with_id: replaceWithId } } }), onSuccess }),
    rescan: useMutation({ mutationFn: (scope?: "uncategorized" | "all") => unwrap(api.POST("/api/categories/rescan", { params: { query: scope ? { scope } : {} } })), onSuccess }),
    seedDefaults: useMutation({ mutationFn: () => unwrap(api.POST("/api/categories/seed-defaults")), onSuccess }),
  };
}

/** `cleared`: of the `updated`, those left without a category (no rule matches
 *  them any more). `manual_disagreements`: hand-labelled rows the rules would
 *  classify differently — never rewritten, only counted (scope "all"). */
export interface RescanResult { updated: number; cleared: number; total: number; conflicts: number; manual_disagreements: number }

/** What applying the rules to uncategorised transactions WOULD do, without
 *  writing anything — used to offer "apply now" right after a rule is saved. */
export async function previewRescan(scope?: "uncategorized" | "all"): Promise<RescanResult> {
  return (await unwrap(api.POST("/api/categories/rescan", { params: { query: { dry_run: true, ...(scope ? { scope } : {}) } } }))) as RescanResult;
}

export function useRuleMutations() {
  const invalidate = useInvalidate();
  // Conflict flags and "sans règle" are computed server-side from the ruleset,
  // so the transaction list and analytics go stale when a rule changes.
  const onSuccess = () => invalidate("rules", "categories", "transactions", "analytics");
  return {
    create: useMutation({ mutationFn: ({ categoryId, body }: { categoryId: number; body: CategoryRuleCreate }) => unwrap(api.POST("/api/categories/{category_id}/rules", { params: { path: { category_id: categoryId } }, body })), onSuccess }),
    update: useMutation({ mutationFn: ({ ruleId, body }: { ruleId: number; body: components["schemas"]["CategoryRuleUpdate"] }) => unwrap(api.PUT("/api/categories/rules/{rule_id}", { params: { path: { rule_id: ruleId } }, body })), onSuccess }),
    remove: useMutation({ mutationFn: (ruleId: number) => api.DELETE("/api/categories/rules/{rule_id}", { params: { path: { rule_id: ruleId } } }), onSuccess }),
    merge: useMutation({ mutationFn: ({ ruleIds, logicOperator }: { ruleIds: number[]; logicOperator: string }) => unwrap(api.POST("/api/categories/rules/merge", { body: { rule_ids: ruleIds, logic_operator: logicOperator } })), onSuccess }),
  };
}


export function useSnapshotMutations() {
  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("snapshots", "accounts", "analytics", "investments");
  return {
    create: useMutation({ mutationFn: ({ accountId, body }: { accountId: number; body: components["schemas"]["AccountBalanceSnapshotCreate"] }) => unwrap(api.POST("/api/accounts/{account_id}/snapshots", { params: { path: { account_id: accountId } }, body })), onSuccess }),
    remove: useMutation({ mutationFn: ({ accountId, snapshotId }: { accountId: number; snapshotId: number }) => api.DELETE("/api/accounts/{account_id}/snapshots/{snapshot_id}", { params: { path: { account_id: accountId, snapshot_id: snapshotId } } }), onSuccess }),
  };
}

export function useBudgetMutation() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (q: { category_id: number; month: string; expected_amount_cents: number; account_id?: number | null }) =>
      unwrap(api.PUT("/api/analytics/budget", { params: { query: q } })),
    onSuccess: () => invalidate("budget-full", "analytics", "budget-plan"),
  });
}

// ── Budget plan (envelopes per account) ───────────────────────────────────────
// Every query sits under ["budget-plan"]: whatever changes what the plan reads
// (a transaction, a category, an adjustment, a planned expense) invalidates it.
/** `month` left out: the current one. `keepPrevious`: while another month
 *  loads, the one shown stays (flagged `isPlaceholderData`). */
export function useBudgetPlan(accountId: number | null, month?: string, { keepPrevious = false }: { keepPrevious?: boolean } = {}) {
  return useQuery({
    queryKey: ["budget-plan", "plan", accountId, month ?? null],
    enabled: accountId != null,
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    queryFn: () => unwrap(api.GET("/api/budget-plan", { params: { query: { account_id: accountId as number, month } } })) as Promise<BudgetPlan>,
  });
}
/** The first split the app proposes. One-shot: asked when the editor opens on an account without a plan. */
export function fetchBudgetProposal(accountId: number): Promise<BudgetPlan> {
  return unwrap(api.GET("/api/budget-plan/proposal", { params: { query: { account_id: accountId } } })) as Promise<BudgetPlan>;
}
/** What a plan being edited would read like (each envelope's typical month). Saves nothing. */
export function previewBudgetPlan(accountId: number, envelopes: EnvelopeIn[]): Promise<BudgetPlan> {
  return unwrap(api.POST("/api/budget-plan/preview", { params: { query: { account_id: accountId } }, body: { envelopes } })) as Promise<BudgetPlan>;
}
/** What each category the plan may hold did on this account — the figures the
 *  editor's sheet shows next to the amount being typed. */
export function useBudgetCategoryStats(accountId: number | null, enabled = true) {
  return useQuery({
    queryKey: ["budget-plan", "category-stats", accountId],
    enabled: accountId != null && enabled,
    queryFn: () => unwrap(api.GET("/api/budget-plan/category-stats", { params: { query: { account_id: accountId as number } } })) as Promise<CategoryStats[]>,
  });
}
export function useBudgetEvolution(accountId: number | null, months: number) {
  return useQuery({
    queryKey: ["budget-plan", "evolution", accountId, months],
    enabled: accountId != null,
    queryFn: () => unwrap(api.GET("/api/budget-plan/evolution", { params: { query: { account_id: accountId as number, months } } })) as Promise<BudgetEvolution>,
  });
}
export function useUnplannedSuggestions(accountId: number | null, months: number) {
  return useQuery({
    queryKey: ["budget-plan", "suggestions", accountId, months],
    enabled: accountId != null,
    queryFn: () => unwrap(api.GET("/api/budget-plan/suggestions", { params: { query: { account_id: accountId as number, months } } })) as Promise<UnplannedSuggestion[]>,
  });
}
export function useBudgetPlanMutations() {
  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("budget-plan");
  return {
    save: useMutation({
      // `startMonth` is always sent: left out, the plan would lose its start.
      mutationFn: ({ accountId, envelopes, note, startMonth }: { accountId: number; envelopes: EnvelopeIn[]; note?: string; startMonth: string | null }) =>
        unwrap(api.PUT("/api/budget-plan", { params: { query: { account_id: accountId } }, body: { envelopes, note, start_month: startMonth } })) as Promise<BudgetPlan>,
      onSuccess,
    }),
    // From the current month on; past months keep the amount planned then.
    setAmount: useMutation({
      mutationFn: ({ envelopeId, amountCents }: { envelopeId: number; amountCents: number }) =>
        unwrap(api.PUT("/api/budget-plan/envelopes/{envelope_id}/amount", { params: { path: { envelope_id: envelopeId } }, body: { amount_cents: amountCents } })),
      onSuccess,
    }),
  };
}

// ── Planned expenses (budget forecast layer) ──────────────────────────────────
export interface RecurringPlan {
  category_id: number;
  start_month: string;
  amount_cents: number;
  account_id?: number | null;
  every_n_months: number;
  end_mode: "year" | "count" | "until";
  count?: number | null;
  end_month?: string | null;
}

export function usePlannedExpenseMutations() {
  const qc = useQueryClient();
  // A planned expense shows as a note on its envelope in the budget plan.
  const invalidate = () => { qc.invalidateQueries({ queryKey: ["budget-full"] }); qc.invalidateQueries({ queryKey: ["budget-plan"] }); };
  return {
    create: useMutation({
      mutationFn: (body: { category_id: number; month: string; amount_cents: number; account_id?: number | null }) =>
        mutateJson("/api/planned-expenses", "POST", body),
      onSuccess: invalidate,
    }),
    createRecurring: useMutation({
      mutationFn: (body: RecurringPlan) => mutateJson("/api/planned-expenses/recurring", "POST", body),
      onSuccess: invalidate,
    }),
    confirm: useMutation({
      mutationFn: (id: number) => mutateJson(`/api/planned-expenses/${id}`, "PATCH", { matched: true }),
      onSuccess: invalidate,
    }),
    remove: useMutation({
      mutationFn: (id: number) => mutateJson(`/api/planned-expenses/${id}`, "DELETE"),
      onSuccess: invalidate,
    }),
  };
}

export function useBankProfileMutations() {
  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("bank-profiles");
  return {
    create: useMutation({
      mutationFn: (body: Partial<BankProfile>) =>
        unwrap(api.POST("/api/bank-profiles", { body: body as any })),
      onSuccess,
    }),
    update: useMutation({
      mutationFn: ({ id, body }: { id: number; body: Partial<BankProfile> }) =>
        unwrap(api.PUT("/api/bank-profiles/{profile_id}", { params: { path: { profile_id: id } }, body: body as BankProfile })),
      onSuccess,
    }),
    remove: useMutation({ mutationFn: (id: number) => api.DELETE("/api/bank-profiles/{profile_id}", { params: { path: { profile_id: id } } }), onSuccess }),
  };
}

export function useSystemMutations() {
  const invalidate = useInvalidate();
  return {
    restore: useMutation({
      mutationFn: async (file: File) => {
        const formData = new FormData();
        formData.append("file", file);
        const res = await fetch("/api/system/restore", {
          method: "POST",
          body: formData,
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: "Erreur de restauration" }));
          throw new Error(err.detail || "Erreur lors de la restauration");
        }
        return res.json();
      },
      onSuccess: () => {
        invalidate();
      },
    }),
  };
}

export function useHoldingMutations() {

  const invalidate = useInvalidate();
  const onSuccess = () => invalidate("investments");
  return {
    create: useMutation({
      mutationFn: async ({ accountId, body }: { accountId: number; body: { ticker: string; name: string; quantity: number; cost_basis_cents: number | null; currency?: string; asset_type?: string; added_date?: string | null; notes?: string | null } }) => {
        const res = await fetch(`/api/investments/accounts/${accountId}/holdings`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!res.ok) throw new Error("Failed to create holding");
        return res.json();
      },
      onSuccess,
    }),
    update: useMutation({
      mutationFn: ({ holdingId, body }: { holdingId: number; body: Record<string, unknown> }) =>
        mutateJson(`/api/investments/holdings/${holdingId}`, "PUT", body),
      onSuccess,
    }),
    remove: useMutation({
      mutationFn: async (holdingId: number) => {
        const res = await fetch(`/api/investments/holdings/${holdingId}`, { method: "DELETE" });
        if (!res.ok) throw new Error("Failed to delete holding");
        return res.json();
      },
      onSuccess,
    }),
  };
}

// ── Holdings Import ──────────────────────────────────────────────────────────
export interface ParsedHoldingPreview {
  ticker: string;
  name: string;
  quantity: number;
  cost_basis_cents: number;
  currency: string;
  asset_type: string;
  last_price_cents: number | null;
  isin: string | null;
  is_duplicate: boolean;
  existing_holding_id: number | null;
  existing_quantity: number | null;
  existing_cost_basis_cents: number | null;
}
export interface HoldingsImportPreviewResponse {
  format: string;
  holdings: ParsedHoldingPreview[];
  total: number;
  duplicates: number;
}
export interface HoldingImportItem {
  ticker: string;
  name: string;
  quantity: number;
  cost_basis_cents: number;
  currency: string;
  asset_type: string;
  last_price_cents: number | null;
  isin: string | null;
  duplicate_action: "skip" | "replace" | "merge";
}
export interface HoldingsImportConfirmResponse {
  created: number;
  updated: number;
  skipped: number;
}

export async function holdingsImportPreview(file: File, accountId: number): Promise<HoldingsImportPreviewResponse> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`/api/investments/import/preview?account_id=${accountId}`, { method: "POST", body: form });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || "Erreur lors de l'aperçu");
  }
  return res.json();
}

export async function holdingsImportConfirm(body: { account_id: number; holdings: HoldingImportItem[] }): Promise<HoldingsImportConfirmResponse> {
  const res = await fetch("/api/investments/import/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error("Erreur lors de l'import");
  return res.json();
}

// ── Holding History ──────────────────────────────────────────────────────────
export interface HistoryPoint {
  date: string;
  close: number;
}
export interface HistoryResponse {
  ticker: string;
  period: string;
  data: HistoryPoint[];
}

/** `source`: the holding's `sync_source` — a Kraken coin's code is not a Yahoo symbol. */
export function useHoldingHistory(ticker: string | null, period: string = "1y", source: string | null = null) {
  return useQuery({
    queryKey: ["holding-history", ticker, period, source],
    enabled: !!ticker,
    staleTime: 3600_000,
    queryFn: async () => {
      const qs = new URLSearchParams({ period, ...(source ? { source } : {}) });
      const res = await fetch(`/api/investments/history/${encodeURIComponent(ticker!)}?${qs}`);
      if (!res.ok) throw new Error("Failed to fetch history");
      return res.json() as Promise<HistoryResponse>;
    },
  });
}

// ── Benchmark comparison ────────────────────────────────────────────────────
export interface BenchmarkInfo {
  key: string;
  ticker: string;
  name: string;
  /** "index": a stock index (Yahoo); "crypto": Bitcoin or Ethereum (Kraken). */
  kind: "index" | "crypto";
}
export interface BenchmarkPoint {
  date: string;
  pct: number;
}
export interface BenchmarkResponse {
  key: string;
  name: string;
  data: BenchmarkPoint[];
}

export function useBenchmarks() {
  return useQuery({
    queryKey: ["benchmarks"],
    staleTime: Infinity,
    queryFn: async () => {
      const res = await fetch("/api/investments/benchmarks");
      if (!res.ok) throw new Error("Failed to fetch benchmarks");
      return res.json() as Promise<BenchmarkInfo[]>;
    },
  });
}

export function useBenchmarkHistory(key: string | null, period: string = "1y") {
  return useQuery({
    queryKey: ["benchmark-history", key, period],
    enabled: !!key,
    staleTime: 3600_000,
    queryFn: async () => {
      const res = await fetch(`/api/investments/benchmark/${encodeURIComponent(key!)}?period=${period}`);
      if (!res.ok) throw new Error("Failed to fetch benchmark");
      return res.json() as Promise<BenchmarkResponse>;
    },
  });
}

export interface PortfolioPerformance {
  account_id: number;
  name: string;
  data: BenchmarkPoint[];
}

export function usePortfolioPerformance(accountId: number | null, period: string = "1y") {
  return useQuery({
    queryKey: ["portfolio-performance", accountId, period],
    enabled: accountId != null,
    staleTime: 3600_000,
    queryFn: async () => {
      const res = await fetch(`/api/investments/accounts/${accountId}/performance?period=${period}`);
      if (!res.ok) throw new Error("Failed to fetch portfolio performance");
      return res.json() as Promise<PortfolioPerformance>;
    },
  });
}

export function useRefreshPrices() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async () => {
      const res = await fetch("/api/investments/refresh-prices", { method: "POST" });
      if (!res.ok) throw new Error("Failed to refresh prices");
      return res.json();
    },
    onSuccess: () => invalidate("investments"),
  });
}

export interface Profile {
  id: number;
  name: string;
  color: string;
  is_default: boolean;
  enabled_modules?: string[];
  /** Switching to it asks for its PIN (the API refuses it without an unlock token). */
  has_pin?: boolean;
}

export function useProfiles() {
  return useQuery({
    queryKey: ["profiles"],
    staleTime: 60_000,
    queryFn: async () => {
      const res = await fetch("/api/profiles");
      if (!res.ok) throw new Error("Failed to fetch profiles");
      return res.json() as Promise<Profile[]>;
    },
  });
}

export function useActiveProfile() {
  const { data: profiles = [] } = useProfiles();
  if (typeof window === "undefined") return null;
  const storeStr = localStorage.getItem("finance-active-profile");
  let activeId: number | null = null;
  if (storeStr) {
    try {
      const parsed = JSON.parse(storeStr);
      activeId = parsed?.state?.activeProfileId ?? null;
    } catch {}
  }
  if (activeId != null) {
    const found = profiles.find((p) => p.id === activeId);
    if (found) return found;
  }
  return profiles.find((p) => p.is_default) ?? profiles[0] ?? null;
}

export function useProfileMutations() {
  const qc = useQueryClient();
  const onSuccess = () => qc.invalidateQueries({ queryKey: ["profiles"] });
  return {
    create: useMutation({
      mutationFn: async (body: { name: string; color?: string; enabled_modules?: string[] }) => {
        const res = await fetch("/api/profiles", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        if (!res.ok) throw new Error("Failed to create profile");
        return res.json() as Promise<Profile>;
      },
      onSuccess,
    }),
    update: useMutation({
      mutationFn: async ({ id, body }: { id: number; body: { name?: string; color?: string; enabled_modules?: string[] } }) =>
        mutateJson(`/api/profiles/${id}`, "PUT", body) as Promise<Profile>,
      onSuccess,
    }),
    remove: useMutation({
      mutationFn: async (id: number) => {
        await mutateJson(`/api/profiles/${id}`, "DELETE");
      },
      onSuccess,
    }),
  };
}

/** A profile's PIN: unlock (trade it for a token), lock, set / change / remove.
 *  Errors carry the API's French `detail` (wrong PIN, wait before retrying…). */
export function useProfilePin() {
  const qc = useQueryClient();
  const { setToken, clearToken } = useProfileUnlockStore.getState();
  return {
    unlock: useMutation({
      mutationFn: async ({ id, pin }: { id: number; pin: string }) =>
        mutateJson(`/api/profiles/${id}/unlock`, "POST", { pin }) as Promise<{ token: string }>,
      onSuccess: (res, { id }) => setToken(id, res.token),
    }),
    setPin: useMutation({
      mutationFn: async ({ id, pin, currentPin }: { id: number; pin: string | null; currentPin?: string }) =>
        mutateJson(`/api/profiles/${id}/pin`, "PUT", { pin, current_pin: currentPin ?? null }) as Promise<{ has_pin: boolean; token: string | null }>,
      onSuccess: (res, { id }) => {
        // Token first, then the list: in between, the shell would see a profile
        // with a PIN and no token (or the reverse) and flash the lock screen.
        if (res.token) setToken(id, res.token);
        qc.setQueryData<Profile[]>(["profiles"], (list) =>
          list?.map((p) => (p.id === id ? { ...p, has_pin: res.has_pin } : p)),
        );
        if (!res.token) clearToken(id);
        qc.invalidateQueries({ queryKey: ["profiles"] });
      },
    }),
  };
}

/** Forget this tab's token for the profile (server side too): it asks for its PIN again. */
export async function lockProfile(id: number): Promise<void> {
  try {
    await fetch(`/api/profiles/${id}/lock`, { method: "POST" });
  } catch {
    /* the token is dropped here anyway; the server forgets it within its idle time */
  }
  useProfileUnlockStore.getState().clearToken(id);
}

export interface IbkrStatus {
  configured: boolean;
  auto_sync: boolean;
  account_id: number | null;
  last_sync: string | null;
  last_status: string | null;
  min_interval_seconds: number;
}

export function useIbkrStatus() {
  return useQuery({
    queryKey: ["investments", "ibkr-status"],
    queryFn: async () => {
      const res = await fetch("/api/investments/ibkr/status");
      if (!res.ok) throw new Error("Failed to fetch IBKR status");
      return res.json() as Promise<IbkrStatus>;
    },
  });
}

// Fetches IBKR positions and returns a preview to feed HoldingsImportReview.
// Confirm reuses the existing holdingsImportConfirm.
export function useIbkrSyncPreview() {
  return useMutation({
    mutationFn: async (accountId?: number): Promise<HoldingsImportPreviewResponse> => {
      const qs = accountId ? `?account_id=${accountId}` : "";
      const res = await fetch(`/api/investments/ibkr/sync-preview${qs}`, { method: "POST" });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error(body?.detail ?? "Échec de la synchronisation IBKR");
      }
      return res.json();
    },
  });
}

export function useResolveTickers() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async () => {
      const res = await fetch("/api/investments/resolve-tickers", { method: "POST" });
      if (!res.ok) throw new Error("Failed to resolve tickers");
      return res.json() as Promise<{ resolved: number }>;
    },
    onSuccess: () => invalidate("investments"),
  });
}

export function useSettingMutation() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async ({ key, value }: { key: string; value: string }) => {
      const res = await fetch(`/api/settings/${key}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value }),
      });
      if (!res.ok) throw new Error("Failed to update setting");
      return res.json();
    },
    onSuccess: () => invalidate("settings", "analytics", "budget-full", "investments"),
  });
}

// ── Kraken (key that can only query funds) ──────────────────────────────────────────────────────────────────────────────────
export interface KrakenStatus {
  configured: boolean;
  has_key: boolean;
  has_secret: boolean;
  account_id: number | null;
  auto_sync: boolean;
  last_sync: string | null;
  last_status: string | null;
}
export type KrakenLine = components["schemas"]["KrakenLine"];
export type KrakenSyncPreview = components["schemas"]["KrakenSyncPreview"];
export type KrakenSyncResult = components["schemas"]["KrakenSyncResult"];

export function useKrakenStatus() {
  return useQuery({
    queryKey: ["investments", "kraken-status"],
    queryFn: async () => {
      const res = await fetch("/api/investments/kraken/status");
      if (!res.ok) throw new Error("Failed to fetch Kraken status");
      return res.json() as Promise<KrakenStatus>;
    },
  });
}

/** The key works, reads the balances and cannot withdraw. */
export function useKrakenTest() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: () => mutateJson("/api/investments/kraken/test", "POST") as Promise<{ read_only: boolean }>,
    onSettled: () => invalidate("investments"),
  });
}

/** What a sync would change. Writes nothing. */
export function useKrakenSyncPreview() {
  return useMutation({
    mutationFn: () => mutateJson("/api/investments/kraken/sync-preview", "POST") as Promise<KrakenSyncPreview>,
  });
}

/** Reads Kraken again and applies it (never the preview the browser holds). */
export function useKrakenSync() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: () => mutateJson("/api/investments/kraken/sync", "POST") as Promise<KrakenSyncResult>,
    onSettled: () => invalidate("investments", "analytics"),
  });
}

// ── Shared JSON fetch helper (throws backend `detail` on error) ───────────────
async function mutateJson(url: string, method: string, body?: unknown) {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail ?? "Requête échouée");
  }
  return res.status === 204 ? null : res.json();
}

// ── Goals ───────────────────────────────────────────────────────────────────
export interface Goal {
  id: number;
  name: string;
  target_amount_cents: number;
  current_amount_cents: number;
  progress_pct: number;
  deadline: string | null;
  color: string;
  icon: string;
  linked_account_id: number | null;
  is_linked: boolean;
  linked_account_name: string | null;
  monthly_needed_cents: number | null;
  projected_months: number | null;
  projected_date: string | null;
}
export interface GoalContribution {
  id: number;
  goal_id: number;
  date: string;
  amount_cents: number;
  note: string | null;
  created_at: string;
}
export interface GoalCreate {
  name: string;
  target_amount_cents: number;
  deadline?: string | null;
  color?: string;
  icon?: string;
  linked_account_id?: number | null;
  initial_amount_cents?: number;
}
export interface GoalUpdate {
  name?: string;
  target_amount_cents?: number;
  deadline?: string | null;
  color?: string;
  icon?: string;
  linked_account_id?: number | null;
}

export function useGoals() {
  return useQuery({
    queryKey: ["goals"],
    queryFn: async () => {
      const res = await fetch("/api/goals");
      if (!res.ok) throw new Error("Failed to fetch goals");
      return res.json() as Promise<Goal[]>;
    },
  });
}

export function useGoalMutations() {
  const qc = useQueryClient();
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["goals"] });
    qc.invalidateQueries({ queryKey: ["analytics"] });
  };
  return {
    create: useMutation({ mutationFn: (body: GoalCreate) => mutateJson("/api/goals", "POST", body), onSuccess: invalidate }),
    update: useMutation({ mutationFn: ({ id, body }: { id: number; body: GoalUpdate }) => mutateJson(`/api/goals/${id}`, "PUT", body), onSuccess: invalidate }),
    delete: useMutation({ mutationFn: (id: number) => mutateJson(`/api/goals/${id}`, "DELETE"), onSuccess: invalidate }),
  };
}

export function useGoalContributions(goalId: number | null) {
  return useQuery({
    queryKey: ["goal-contributions", goalId],
    enabled: goalId != null,
    queryFn: async () => {
      const res = await fetch(`/api/goals/${goalId}/contributions`);
      if (!res.ok) throw new Error("Failed to fetch contributions");
      return res.json() as Promise<GoalContribution[]>;
    },
  });
}

export function useGoalContributionMutations(goalId: number) {
  const qc = useQueryClient();
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["goal-contributions", goalId] });
    qc.invalidateQueries({ queryKey: ["goals"] });
    qc.invalidateQueries({ queryKey: ["analytics"] });
  };
  return {
    add: useMutation({ mutationFn: (body: { date: string; amount_cents: number; note?: string | null }) => mutateJson(`/api/goals/${goalId}/contributions`, "POST", body), onSuccess: invalidate }),
    remove: useMutation({ mutationFn: (cid: number) => mutateJson(`/api/goals/${goalId}/contributions/${cid}`, "DELETE"), onSuccess: invalidate }),
  };
}

// ── Loans (amortization) ──────────────────────────────────────────────────────
export interface LoanExtraPayment {
  id: number;
  account_id: number;
  date: string;
  amount_cents: number;
  note: string | null;
  created_at: string;
}
export interface Loan {
  id: number;
  name: string;
  bank_name: string;
  currency: string;
  color: string;
  principal_cents: number | null;
  interest_rate_pct: number | null;
  monthly_payment_cents: number;
  term_months: number | null;
  start_date: string | null;
  remaining_cents: number;
  paid_principal_cents: number;
  progress_pct: number;
  months_elapsed: number;
  months_remaining: number;
  actual_term_months: number;
  payoff_date: string | null;
  interest_total_cents: number;
  interest_paid_cents: number;
  interest_remaining_cents: number;
  extra_paid_cents: number;
  computable: boolean;
  insufficient_payment: boolean;
  extra_payments: LoanExtraPayment[];
}
export interface LoanScheduleRow {
  date: string;
  payment_cents: number;
  interest_cents: number;
  principal_cents: number;
  balance_cents: number;
}
export interface LoanSchedule extends Loan {
  account_id: number;
  schedule: LoanScheduleRow[];
}

export function useLoans() {
  return useQuery({
    queryKey: ["loans"],
    queryFn: async () => {
      const res = await fetch("/api/loans");
      if (!res.ok) throw new Error("Failed to fetch loans");
      return res.json() as Promise<Loan[]>;
    },
  });
}

export function useLoanSchedule(accountId: number | null) {
  return useQuery({
    queryKey: ["loan-schedule", accountId],
    enabled: accountId != null,
    queryFn: async () => {
      const res = await fetch(`/api/loans/${accountId}/schedule`);
      if (!res.ok) throw new Error("Failed to fetch schedule");
      return res.json() as Promise<LoanSchedule>;
    },
  });
}

export function useLoanPaymentMutations(accountId: number) {
  const qc = useQueryClient();
  const invalidate = () => {
    ["loans", "analytics", "accounts"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
    qc.invalidateQueries({ queryKey: ["loan-schedule", accountId] });
  };
  return {
    add: useMutation({ mutationFn: (body: { date: string; amount_cents: number; note?: string | null }) => mutateJson(`/api/loans/${accountId}/payments`, "POST", body), onSuccess: invalidate }),
    remove: useMutation({ mutationFn: (pid: number) => mutateJson(`/api/loans/${accountId}/payments/${pid}`, "DELETE"), onSuccess: invalidate }),
  };
}

// ── Salaire & impôts ────────────────────────────────────────────────────────
export interface PayrollParam {
  key: string;
  label: string;
  type: "select" | "int" | "text" | "bool";
  default: string | number | boolean | null;
  help: string | null;
  options: { value: string; label: string }[];
  min: number | null;
  max: number | null;
  show_if: { key: string; value: unknown } | null;
}
export interface PayrollPack {
  id: string;
  label: string;
  country: string;
  currency: string;
  params: PayrollParam[];
}
export type PayrollSituation = components["schemas"]["PayrollSituationOut"];
export type PayrollSituationIn = components["schemas"]["PayrollSituationIn"];
export type Employer = components["schemas"]["EmployerOut"];
export type EmployerIn = components["schemas"]["EmployerIn"];
export type Payslip = components["schemas"]["PayslipOut"];
export type PayslipIn = components["schemas"]["PayslipIn"];
export type PayslipLineIn = components["schemas"]["PayslipLineIn"];
export type PayslipRead = components["schemas"]["PayslipReadOut"];
export type PayslipLabelRule = components["schemas"]["PayslipLabelRuleOut"];

const payrollGet = <T,>(path: string) => async () => {
  const res = await fetch(`/api/payroll/${path}`);
  if (!res.ok) throw new Error("Données de salaire indisponibles");
  return res.json() as Promise<T>;
};

export function usePayrollPacks() {
  return useQuery({ queryKey: ["payroll", "packs"], staleTime: Infinity, queryFn: payrollGet<PayrollPack[]>("packs") });
}
export function usePayrollSituations() {
  return useQuery({ queryKey: ["payroll", "situations"], queryFn: payrollGet<PayrollSituation[]>("situations") });
}
export function usePayrollEmployers() {
  return useQuery({ queryKey: ["payroll", "employers"], queryFn: payrollGet<Employer[]>("employers") });
}
export function usePayslips() {
  return useQuery({ queryKey: ["payroll", "payslips"], queryFn: payrollGet<Payslip[]>("payslips") });
}
/** Rates to add payslips paid in other currencies up in `to`; idle while `to` is null.
 *  Under « payroll »: saving or deleting a payslip fetches them again. */
export function usePayrollFx(to: string | null) {
  return useQuery({
    queryKey: ["payroll", "fx", to], enabled: to != null,
    queryFn: payrollGet<components["schemas"]["PayrollFxOut"]>(`fx?to=${encodeURIComponent(to ?? "")}`),
  });
}
export function usePayrollLabelRules() {
  return useQuery({ queryKey: ["payroll", "label-rules"], queryFn: payrollGet<PayslipLabelRule[]>("label-rules") });
}

/** Read payslip PDFs into proposals. Saves nothing — not even the files. */
export async function readPayslips(files: File[], pack: string, employerId?: number | null): Promise<PayslipRead[]> {
  const form = new FormData();
  for (const f of files) form.append("files", f);
  const qs = new URLSearchParams({ pack, ...(employerId != null ? { employer_id: String(employerId) } : {}) });
  const res = await fetch(`/api/payroll/read?${qs}`, { method: "POST", body: form });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.detail ?? "Lecture impossible");
  }
  return res.json();
}

/** A saved payslip's PDF in a new tab. Fetched, so the profile header goes
 *  along: a plain link would ask for the default profile's document. */
export async function openPayslipDocument(documentId: number): Promise<void> {
  const tab = window.open("", "_blank");
  try {
    const res = await fetch(`/api/payroll/documents/${documentId}`);
    if (!res.ok) throw new Error("PDF introuvable");
    const url = URL.createObjectURL(await res.blob());
    if (tab) tab.location.href = url;
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (e) {
    tab?.close();
    throw e;
  }
}

export function usePayrollMutations() {
  const invalidate = useInvalidate();
  const onSettled = () => invalidate("payroll");
  return {
    saveSituation: useMutation({
      mutationFn: (body: PayrollSituationIn) => mutateJson("/api/payroll/situations", "POST", body) as Promise<PayrollSituation>,
      onSettled,
    }),
    deleteSituation: useMutation({ mutationFn: (id: number) => mutateJson(`/api/payroll/situations/${id}`, "DELETE"), onSettled }),
    createEmployer: useMutation({
      mutationFn: (body: EmployerIn) => mutateJson("/api/payroll/employers", "POST", body) as Promise<Employer>,
      onSettled,
    }),
    updateEmployer: useMutation({
      mutationFn: ({ id, body }: { id: number; body: EmployerIn }) => mutateJson(`/api/payroll/employers/${id}`, "PUT", body) as Promise<Employer>,
      onSettled,
    }),
    deleteEmployer: useMutation({ mutationFn: (id: number) => mutateJson(`/api/payroll/employers/${id}`, "DELETE"), onSettled }),
    /** A checked payslip, with its PDF when it was read from one. */
    savePayslip: useMutation({
      mutationFn: async ({ body, file }: { body: PayslipIn; file?: File | null }) => {
        const form = new FormData();
        form.append("data", JSON.stringify(body));
        if (file) form.append("file", file);
        const res = await fetch("/api/payroll/payslips", { method: "POST", body: form });
        if (!res.ok) {
          const err = await res.json().catch(() => null);
          throw new Error(err?.detail ?? "Enregistrement impossible");
        }
        return res.json() as Promise<Payslip>;
      },
      onSettled,
    }),
    updatePayslip: useMutation({
      mutationFn: ({ id, body }: { id: number; body: PayslipIn }) => mutateJson(`/api/payroll/payslips/${id}`, "PUT", body) as Promise<Payslip>,
      onSettled,
    }),
    deletePayslip: useMutation({ mutationFn: (id: number) => mutateJson(`/api/payroll/payslips/${id}`, "DELETE"), onSettled }),
  };
}
