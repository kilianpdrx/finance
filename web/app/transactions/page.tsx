"use client";

import { useEffect, useMemo, useState } from "react";
import { format } from "date-fns";
import { fr } from "date-fns/locale";
import { toast } from "sonner";
import Link from "next/link";
import { Plus, Download, Shuffle, Trash2, CheckCheck, ArrowLeftRight, X, Inbox, ChevronLeft, ChevronRight, Pencil, Ban, Undo2, Archive, Upload, Wand2, SlidersHorizontal } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Switch } from "@/components/ui/switch";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { Table, TableHeader, TableBody, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CategorySelect, ArchivedBadge, ClosedBadge } from "@/components/transactions/category-select";
import { SearchBox } from "@/components/transactions/search-box";
import { AccountTile } from "@/components/accounts/account-select";
import { ACCOUNT_TYPE_LABELS } from "@/components/accounts/account-dialog";
import { TransactionDialog } from "@/components/transactions/transaction-dialog";
import { ConflictBadge } from "@/components/transactions/conflict-badge";
import { CategorySourceBadge } from "@/components/transactions/category-source-badge";
import { RuleDialog } from "@/components/settings/rule-dialog";
import { SameLabelBar } from "@/components/transactions/same-label-bar";
import { UncategorizedPanel } from "@/components/transactions/uncategorized-panel";
import { RecurringPanel } from "@/components/transactions/recurring-panel";
import { ImportsPanel } from "@/components/transactions/imports-panel";
import { RuleDisagreementBadge } from "@/components/transactions/rule-disagreement-badge";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { SortHeader, type SortState } from "@/components/ui/sort-header";
import { useConfirm } from "@/components/ui/confirm-dialog";
import {
  useAllAccounts, useCategories, useTransactionMeta, useTransactions, useTransactionCount, useTransactionStats, useTransactionMutations,
  fetchTransactionIds, fetchSimilarUncategorized,
  type TransactionFilters, type Transaction, type Account, type Category, type CategoryRule, type SimilarUncategorized,
} from "@/lib/api/hooks";
import { orderCategoryTree } from "@/lib/group";
import { formatCents } from "@/lib/format";

const PAGE = 100;
const ALL = "__all__";
const UNCAT = "__uncat__";
const CATEGORIZED = "__has_cat__";

type SortCol = NonNullable<TransactionFilters["sort_by"]>;

export default function TransactionsPage() {
  // Closed accounts are included here so their history stays filterable and
  // attributable (they keep their transactions; only their balance is retired).
  const { data: allAccounts = [] } = useAllAccounts();
  const { data: categories = [] } = useCategories();
  const { data: meta } = useTransactionMeta();
  const mut = useTransactionMutations();
  const confirm = useConfirm();

  // The account filter only lists current accounts (no savings/credit/investment),
  // including closed ones so past transactions remain reachable.
  const txAccounts = useMemo(() => allAccounts.filter((a) => a.account_type === "courant"), [allAccounts]);
  const accountNames = useMemo(() => Object.fromEntries(allAccounts.map((a) => [a.id, a.name])) as Record<number, string>, [allAccounts]);

  const [search, setSearch] = useState("");
  const [account, setAccount] = useState(ALL);
  const [category, setCategory] = useState(ALL);
  const [type, setType] = useState(ALL); // all | debit | credit
  // all | rule (classified automatically) | manual | contradicts (by hand, and the rules say otherwise)
  const [source, setSource] = useState(ALL);
  // « Réappliquer les règles » links here to show what it left alone. Read once,
  // after hydration: the page is prerendered and knows no query string.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("classement") === "desaccord") setSource("contradicts");
  }, []);
  // Transactions · Récurrents · Sans règle · Imports. The account filter is shared by all four.
  const [tab, setTab] = useState("list");
  // ?tab=imports — the importer's last screen links here.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("tab") === "imports") setTab("imports");
  }, []);
  const [hideTransfers, setHideTransfers] = useState(true);
  const [month, setMonth] = useState(ALL);
  const [filtersOpen, setFiltersOpen] = useState(false); // phone only: they fold behind a button
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Set<number>>(new Set());

  const [dialogOpen, setDialogOpen] = useState(false);
  const [editing, setEditing] = useState<Transaction | null>(null);
  const openCreate = () => { setEditing(null); setDialogOpen(true); };
  const openEdit = (t: Transaction) => { setEditing(t); setDialogOpen(true); };
  const [editingRule, setEditingRule] = useState<CategoryRule | null>(null);
  const [rulePrefill, setRulePrefill] = useState<{ description: string; categoryId: number | null } | null>(null);
  // null = the default order (most recent first).
  const [sort, setSort] = useState<SortState<SortCol> | null>(null);
  const changeSort = (next: SortState<SortCol> | null) => { setSort(next); setPage(0); };
  const [panelOpen, setPanelOpen] = useState(false);
  // Set right after a row was categorised, when other uncategorised rows share its label.
  const [sameLabel, setSameLabel] = useState<{ categoryId: number; similar: SimilarUncategorized } | null>(null);

  const isSentinel = (c: string) => c === ALL || c === UNCAT || c === CATEGORIZED;
  const filters: TransactionFilters = useMemo(() => ({
    search: search || undefined,
    account_id: account === ALL ? undefined : Number(account),
    category_id: isSentinel(category) ? undefined : Number(category),
    uncategorized: category === UNCAT ? true : undefined,
    categorized: category === CATEGORIZED ? true : undefined,
    is_debit: type === ALL ? undefined : type === "debit",
    category_source: source === "rule" || source === "manual" ? source : undefined,
    contradicts_rule: source === "contradicts" ? true : undefined,
    is_internal_transfer: hideTransfers ? false : undefined,
    month: month === ALL ? undefined : month,
    sort_by: sort?.col,
    sort_dir: sort?.dir,
    limit: PAGE,
    offset: page * PAGE,
  }), [search, account, category, type, source, hideTransfers, month, page, sort]);

  const { data: rows = [], isLoading, isFetching } = useTransactions(filters);
  const { data: countData } = useTransactionCount(filters);
  const { data: stats } = useTransactionStats(filters);

  const noFilter = !search && account === ALL && category === ALL && type === ALL && source === ALL && month === ALL;
  const nothingImportedYet = noFilter && stats?.total === 0;

  const allSelected = rows.length > 0 && rows.every((r) => selected.has(r.id));
  const someSelected = rows.some((r) => selected.has(r.id));

  const toggleAll = () => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allSelected) rows.forEach((r) => next.delete(r.id));
      else rows.forEach((r) => next.add(r.id));
      return next;
    });
  };
  const toggleRow = (id: number) =>
    setSelected((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const clearSelection = () => setSelected(new Set());

  // "Select all matching" across pages (not just the visible page).
  const total = countData?.total ?? rows.length;
  const hasMorePages = total > rows.length;
  const allMatchingSelected = total > 0 && selected.size >= total;
  const selectAllMatching = async () => {
    try {
      const allIds = await fetchTransactionIds(filters);
      setSelected(new Set(allIds));
    } catch (e) { toast.error(e instanceof Error ? e.message : "Erreur"); }
  };

  const ids = [...selected];
  const runBulk = async (fn: () => Promise<unknown>, msg: string) => {
    try { await fn(); toast.success(msg); clearSelection(); }
    catch (e) { toast.error(e instanceof Error ? e.message : "Erreur"); }
  };

  const catName = (id: number) => categories.find((c) => c.id === id)?.name ?? "cette catégorie";

  // Categorising one row: afterwards, OFFER to classify the other uncategorised
  // rows with the same label (never done silently — see SameLabelBar).
  const setRowCategory = (t: Transaction, cid: number | null) =>
    mut.update.mutate({ id: t.id, body: { category_id: cid } }, {
      onSuccess: async () => {
        toast.success("Catégorie mise à jour");
        if (cid == null) { setSameLabel(null); return; }
        try {
          const similar = await fetchSimilarUncategorized(t.id, cid);
          setSameLabel(similar.count > 0 ? { categoryId: cid, similar } : null);
        } catch { setSameLabel(null); }   // the offer is a convenience; the edit itself succeeded
      },
    });
  // « ≠ règle » → « Suivre la règle »: the user's own decision to let the rule win.
  const followRule = (t: Transaction) =>
    mut.applyRules.mutate(t.id, {
      onSuccess: () => toast.success(t.rule_category_id != null ? `Classée en ${catName(t.rule_category_id)} par la règle` : "Règle suivie"),
      onError: (e) => toast.error(e instanceof Error ? e.message : "Erreur"),
    });
  const applySameLabel = async () => {
    if (!sameLabel) return;
    try {
      const { updated } = await mut.bulkCategory.mutateAsync({
        ids: sameLabel.similar.transaction_ids, category_id: sameLabel.categoryId, only_uncategorized: true,
      });
      toast.success(`${updated} transaction${updated > 1 ? "s" : ""} classée${updated > 1 ? "s" : ""} en ${catName(sameLabel.categoryId)}`);
      setSameLabel(null);
    } catch (e) { toast.error(e instanceof Error ? e.message : "Erreur"); }
  };
  const openRuleFor = (prefill: { description: string; categoryId: number | null }) => {
    setSameLabel(null);
    setPanelOpen(false);
    setRulePrefill(prefill);
  };

  const detectTransfers = async () => {
    try {
      const { detected_pairs: n } = (await mut.detectTransfers.mutateAsync()) as { detected_pairs: number };
      if (n > 0) toast.success(`${n} virement(s) interne(s) détecté(s)`, { description: "Ils ne comptent plus dans vos dépenses ni vos revenus." });
      else toast.info("Aucun nouveau virement interne détecté");
    } catch (e) { toast.error(e instanceof Error ? e.message : "Erreur"); }
  };

  const exportHref = useMemo(() => {
    const p = new URLSearchParams();
    Object.entries(filters).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "" && !["limit", "offset", "sort_by", "sort_dir"].includes(k)) p.set(k, String(v));
    });
    return `/api/transactions/export?${p}`;
  }, [filters]);

  const accountFilter = (
    <AccountFilter value={account} onChange={(v) => { setAccount(v); setPage(0); }} accounts={txAccounts} width="w-44" />
  );

  const activeFilters = [account, category, type, source, month].filter((v) => v !== ALL).length;

  return (
    <div className="space-y-4">
      <Tabs value={tab} onValueChange={setTab} className="space-y-4">
      <TabsList>
        <TabsTrigger value="list">Transactions</TabsTrigger>
        <TabsTrigger value="recurring">Récurrents</TabsTrigger>
        <TabsTrigger value="uncovered">Sans règle</TabsTrigger>
        <TabsTrigger value="imports">Imports</TabsTrigger>
      </TabsList>

      {/* ── Imports: each file imported, where it went, and the way back. ── */}
      <TabsContent value="imports" className="space-y-4">
        {accountFilter}
        {tab === "imports" && (
          <ImportsPanel accountId={account === ALL ? null : Number(account)} categories={categories} accountNames={accountNames} />
        )}
      </TabsContent>

      {/* ── Récurrents / Sans règle: the labels that come back, and the ones no
             rule classifies yet. Here rather than in Analyses: this is where
             transactions get classified and rules get written. ── */}
      {(["recurring", "uncovered"] as const).map((kind) => (
        <TabsContent key={kind} value={kind} className="space-y-4">
          {accountFilter}
          <RecurringPanel kind={kind} accountId={account === ALL ? null : Number(account)} categories={categories}
            accountNames={accountNames} onCreateRule={openRuleFor} />
        </TabsContent>
      ))}

      <TabsContent value="list" className="space-y-4">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-2">
        <SearchBox onSearch={(v) => { setSearch(v); setPage(0); }} placeholder="Rechercher un libellé ou un montant…" />
        <Button variant="outline" className="md:hidden" aria-expanded={filtersOpen} onClick={() => setFiltersOpen((v) => !v)}>
          <SlidersHorizontal className="size-4" /> Filtres{activeFilters > 0 && ` (${activeFilters})`}
        </Button>
        <div className={`md:contents ${filtersOpen ? "max-md:grid max-md:w-full max-md:grid-cols-2 max-md:gap-2 max-md:[&>button]:w-full" : "max-md:hidden"}`}>
        {accountFilter}
        <CategoryFilter value={category} onChange={(v) => { setCategory(v); setPage(0); }} categories={categories}
          accountNames={accountNames} accountFilter={account === ALL ? null : Number(account)} width="w-56" />
        <FilterSelect value={type} onChange={(v) => { setType(v); setPage(0); }} placeholder="Type" width="w-32"
          options={[{ value: ALL, label: "Tout" }, { value: "debit", label: "Dépenses" }, { value: "credit", label: "Revenus" }]} />
        {/* How the category got there: a rule did it, or it was chosen by hand. */}
        <FilterSelect value={source} onChange={(v) => { setSource(v); setPage(0); }} placeholder="Classement" width="w-44"
          options={[
            { value: ALL, label: "Tout classement" }, { value: "rule", label: "Classées automatiquement" },
            { value: "manual", label: "Classées à la main" }, { value: "contradicts", label: "Contredisent une règle" },
          ]} />
        <FilterSelect value={month} onChange={(v) => { setMonth(v); setPage(0); }} placeholder="Mois" width="w-36"
          options={[{ value: ALL, label: "Tous les mois" }, ...(meta?.available_months ?? []).map((m) => ({ value: m, label: m }))]} />
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <Switch checked={hideTransfers} onCheckedChange={(v) => { setHideTransfers(v); setPage(0); }} />
          Masquer virements
        </label>
        </div>
      </div>

      {/* Stats + actions */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="text-xs text-muted-foreground">
          {stats ? (
            <>
              <span className="font-semibold text-foreground">{stats.total}</span> transactions
              <span className="mx-1.5 text-border">·</span>
              <span className="text-positive">{stats.categorized}</span> catégorisées
              <span className="mx-1.5 text-border">·</span>
              {stats.uncategorized > 0 ? (
                <button type="button" onClick={() => setPanelOpen(true)}
                  className="rounded underline decoration-dotted underline-offset-2 hover:text-foreground"
                  title="Classer les transactions sans catégorie, regroupées par libellé">
                  <span className="text-warning">{stats.uncategorized}</span> sans catégorie
                </button>
              ) : (
                <><span className="text-warning">0</span> sans catégorie</>
              )}
              <span className="mx-1.5 text-border">·</span>
              <span className="text-info">{stats.transfers}</span> virements
            </>
          ) : (
            <span className="opacity-0">—</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 md:ml-auto">
          <Button variant="outline" size="sm" disabled={mut.detectTransfers.isPending} onClick={detectTransfers}
            title="Repère les mouvements entre vos propres comptes (même montant, sens opposé, à quelques jours d'écart) pour qu'ils ne comptent ni en dépense ni en revenu.">
            <Shuffle className="size-4" /> Détecter virements
          </Button>
          <Button variant="outline" size="sm" asChild>
            <a href={exportHref} download><Download className="size-4" /> Exporter</a>
          </Button>
          {/* Same dialog as Paramètres → Règles: a rule can be written right where
              the transactions it should classify are in view. */}
          <Button variant="outline" size="sm" onClick={() => setRulePrefill({ description: "", categoryId: null })}
            title="Créer une règle de classement automatique">
            <Wand2 className="size-4" /> Nouvelle règle
          </Button>
          <Button size="sm" className="max-md:order-first" onClick={openCreate}><Plus className="size-4" /> Nouvelle</Button>
        </div>
      </div>

      {/* Bulk action bar */}
      {selected.size > 0 && (
        <Card className="flex flex-wrap items-center gap-2 p-3">
          <span className="text-sm font-medium">{selected.size} sélectionnée(s)</span>
          {allSelected && hasMorePages && !allMatchingSelected && (
            <button className="text-xs font-medium text-brand underline underline-offset-2 hover:text-brand/80" onClick={selectAllMatching}>
              Sélectionner les {total} transactions correspondantes
            </button>
          )}
          {allMatchingSelected && hasMorePages && (
            <span className="text-xs text-muted-foreground">Toutes les transactions correspondantes sont sélectionnées.</span>
          )}
          <div className="ml-2 w-48">
            <CategorySelect value={null} placeholder="Catégoriser…" categories={categories} accountNames={accountNames} hideNone
              onChange={(cid) => runBulk(() => mut.bulkCategory.mutateAsync({ ids, category_id: cid }), "Catégorie appliquée")} />
          </div>
          <Button variant="outline" size="sm" onClick={() => runBulk(() => mut.bulkCategory.mutateAsync({ ids, category_id: null }), "Catégorie retirée")}>
            <Ban className="size-4" /> Sans catégorie
          </Button>
          <Button variant="outline" size="sm" onClick={() => runBulk(() => mut.bulkReviewed.mutateAsync({ ids, value: true }), "Marquées vérifiées")}>
            <CheckCheck className="size-4" /> Vérifié
          </Button>
          <Button variant="outline" size="sm" onClick={() => runBulk(() => mut.bulkReviewed.mutateAsync({ ids, value: false }), "Marquées non vérifiées")}>
            <Undo2 className="size-4" /> Non vérifié
          </Button>
          <Button variant="outline" size="sm" onClick={() => runBulk(() => mut.bulkTransfer.mutateAsync({ ids, value: true }), "Marquées virement")}>
            <ArrowLeftRight className="size-4" /> Virement
          </Button>
          <Button variant="destructive" size="sm"
            onClick={async () => {
              const ok = await confirm({
                title: `Supprimer ${selected.size} transaction(s) ?`,
                description: "Cette action est définitive.",
                confirmLabel: "Supprimer",
                destructive: true,
              });
              if (ok) runBulk(() => mut.bulkDelete.mutateAsync(ids), "Supprimées");
            }}>
            <Trash2 className="size-4" /> Supprimer
          </Button>
          <Button variant="ghost" size="sm" onClick={clearSelection}><X className="size-4" /> Annuler</Button>
        </Card>
      )}

      {sameLabel && (
        <SameLabelBar
          similar={sameLabel.similar}
          categoryName={catName(sameLabel.categoryId)}
          busy={mut.bulkCategory.isPending}
          onApply={applySameLabel}
          onCreateRule={() => openRuleFor({ description: sameLabel.similar.rule_pattern, categoryId: sameLabel.categoryId })}
          onDismiss={() => setSameLabel(null)}
        />
      )}

      {/* Table */}
      <Card className="overflow-hidden p-0">
        {isLoading ? (
          <div className="space-y-2 p-4">{Array.from({ length: 10 }).map((_, i) => <Skeleton key={i} className="h-9 w-full" />)}</div>
        ) : rows.length === 0 ? (
          nothingImportedYet ? (
            // Nothing in the profile at all (not a filter with no match): say
            // where transactions come from instead of suggesting to adjust filters.
            <EmptyState icon={Inbox} title="Aucune transaction pour l'instant"
              description="Importez un relevé : le fichier CSV de vos opérations, téléchargé depuis le site de votre banque."
              action={<Button asChild size="sm"><Link href="/importer"><Upload className="size-4" /> Importer un relevé</Link></Button>} />
          ) : (
            <EmptyState icon={Inbox} title="Aucune transaction" description="Ajustez les filtres ou importez un relevé." />
          )
        ) : (
          // On a phone each row folds onto two lines, amount included: as a table it
          // was twice the screen's width and the amount was past the edge.
          <Table className="max-md:block">
            <TableHeader className="max-md:block">
              <TableRow className="hover:bg-transparent max-md:flex max-md:items-center max-md:[&>th]:flex max-md:[&>th]:w-auto max-md:[&>th]:items-center">
                <TableHead className="w-10"><Checkbox checked={allSelected ? true : someSelected ? "indeterminate" : false} onCheckedChange={toggleAll} /></TableHead>
                <TableHead className="w-24"><SortHeader col="date" sort={sort} onSort={changeSort} first="asc">Date</SortHeader></TableHead>
                <TableHead className="max-md:hidden!"><SortHeader col="description" sort={sort} onSort={changeSort} first="asc">Description</SortHeader></TableHead>
                <TableHead className="w-40 max-md:hidden!"><SortHeader col="account" sort={sort} onSort={changeSort} first="asc">Compte</SortHeader></TableHead>
                <TableHead className="w-64"><SortHeader col="category" sort={sort} onSort={changeSort} first="asc">Catégorie</SortHeader></TableHead>
                <TableHead className="w-32 text-right max-md:ml-auto"><SortHeader col="amount" sort={sort} onSort={changeSort}>Montant</SortHeader></TableHead>
                <TableHead className="w-10 max-md:hidden!"></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody className="max-md:block">
              {rows.map((t) => (
                <TableRow key={t.id} data-selected={selected.has(t.id)}
                  className="group max-md:grid max-md:grid-cols-[auto_minmax(0,1fr)_auto_auto_auto] max-md:items-center max-md:gap-x-2 max-md:px-3 max-md:py-2 max-md:[&>td]:p-0">
                  <TableCell className="max-md:row-span-2 max-md:pr-1!"><Checkbox checked={selected.has(t.id)} onCheckedChange={() => toggleRow(t.id)} /></TableCell>
                  <TableCell className="nums whitespace-nowrap text-xs text-muted-foreground max-md:col-start-2 max-md:row-start-2 max-md:truncate">
                    {format(new Date(t.date), "dd MMM yy", { locale: fr })}
                    <span className="md:hidden">, {t.account_name}</span>
                  </TableCell>
                  <TableCell className="max-md:col-span-2 max-md:col-start-2 max-md:row-start-1">
                    <p className="line-clamp-1 font-medium" title={t.description}>{t.description}</p>
                    {(t.is_internal_transfer || t.is_manually_reviewed || t.is_manually_edited || t.category_conflict || t.rule_category_id != null || t.is_unplanned === true) && (
                      <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                        {t.is_internal_transfer && <span className="rounded bg-info/12 px-1 text-info">virement</span>}
                        {t.is_manually_reviewed && <span className="rounded bg-positive/12 px-1 text-positive">vérifié</span>}
                        {t.is_manually_edited && <span className="rounded bg-warning/15 px-1 text-warning" title="Transaction modifiée manuellement">modifié</span>}
                        {t.is_unplanned === true && <span className="rounded bg-muted px-1 text-foreground" title="Dépense imprévue : dans le plan de budget, elle sort de son enveloppe et compte dans la provision">imprévu</span>}
                        {t.category_conflict && <ConflictBadge categories={t.conflict_categories} ruleIds={t.conflict_rule_ids} onEditRule={setEditingRule} />}
                        {t.rule_category_id != null && (
                          <RuleDisagreementBadge currentCategoryId={t.category_id} ruleCategoryId={t.rule_category_id}
                            ruleIds={t.disagreeing_rule_ids ?? []} onEditRule={setEditingRule}
                            onFollow={() => followRule(t)} following={mut.applyRules.isPending} />
                        )}
                      </p>
                    )}
                  </TableCell>
                  <TableCell className="max-w-0 max-md:hidden">
                    <span className="line-clamp-1 text-xs text-muted-foreground" title={t.account_name ?? undefined}>{t.account_name}</span>
                  </TableCell>
                  <TableCell className="max-md:col-span-2 max-md:col-start-3 max-md:row-start-2 max-md:max-w-44">
                    <div className="flex items-center gap-1.5">
                    <CategorySelect
                      value={t.category_id}
                      categories={categories}
                      accountId={t.account_id}
                      accountNames={accountNames}
                      showNamespace
                      className="h-8 min-w-0 flex-1 border-transparent bg-transparent text-xs shadow-none hover:border-border"
                      onChange={(cid) => setRowCategory(t, cid)}
                    />
                    {/* A rule classified it (on import or when rules were applied),
                        as opposed to a category chosen by hand. The slot is kept
                        on every row so the selectors stay aligned. */}
                    <span className="flex shrink-0 justify-start md:w-12">
                      <CategorySourceBadge source={t.category_source} showManual={false} />
                    </span>
                    </div>
                  </TableCell>
                  <TableCell className={`nums blurable text-right font-semibold max-md:col-start-4 max-md:row-start-1 ${t.is_debit ? "text-negative" : "text-positive"}`}>
                    {t.is_debit ? "−" : "+"}{formatCents(t.amount_cents, t.currency, { decimals: 2 })}
                    {/* What the bank actually charged abroad. Shown under the
                        account-currency figure, which is what every total uses. */}
                    {t.original_currency && t.original_amount_cents != null && (
                      <span className="block text-[11px] font-normal text-muted-foreground">
                        {formatCents(t.original_amount_cents, t.original_currency, { decimals: 2 })}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="pr-2 max-md:col-start-5 max-md:row-span-2 max-md:row-start-1">
                    <Button variant="ghost" size="icon" className="size-8 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 no-hover:opacity-100"
                      title="Modifier la transaction" aria-label="Modifier la transaction" onClick={() => openEdit(t)}>
                      <Pencil className="size-4" />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Card>

      {/* Pagination */}
      <div className="flex items-center justify-between text-xs text-muted-foreground">
        <span>{countData?.total ?? rows.length} transaction(s){isFetching ? " · …" : ""}</span>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" disabled={page === 0} onClick={() => setPage((p) => Math.max(0, p - 1))}><ChevronLeft className="size-4" /></Button>
          <span>Page {page + 1}</span>
          <Button variant="outline" size="sm" disabled={rows.length < PAGE} onClick={() => setPage((p) => p + 1)}><ChevronRight className="size-4" /></Button>
        </div>
      </div>

      </TabsContent>
      </Tabs>

      <TransactionDialog open={dialogOpen} onOpenChange={(v) => { setDialogOpen(v); if (!v) setEditing(null); }} transaction={editing} />
      {/* Editing: opened from a « conflit » badge — rules have no priority, so a
          conflict is settled by editing one of the rules involved. Creating: from
          the same-label bar or the "classer par libellé" panel, prefilled. */}
      <RuleDialog open={editingRule !== null || rulePrefill !== null}
        onOpenChange={(v) => { if (!v) { setEditingRule(null); setRulePrefill(null); } }}
        accounts={allAccounts} editing={editingRule} prefill={rulePrefill} />
      <UncategorizedPanel open={panelOpen} onOpenChange={setPanelOpen} categories={categories}
        accountNames={accountNames} onCreateRule={openRuleFor} />
    </div>
  );
}

function FilterSelect({ value, onChange, options, placeholder, width }: {
  value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; placeholder: string; width: string;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={`${width} h-9`}><SelectValue placeholder={placeholder} /></SelectTrigger>
      <SelectContent>
        {options.map((o) => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}
      </SelectContent>
    </Select>
  );
}

/** Rich account filter: coloured tile + name + "bank · type". */
function AccountFilter({ value, onChange, accounts, width }: {
  value: string; onChange: (v: string) => void; accounts: Account[]; width: string;
}) {
  const sel = accounts.find((a) => String(a.id) === value);
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={`${width} h-9`}>
        {sel ? (
          <span className="flex min-w-0 items-center gap-2">
            <AccountTile account={sel} className="size-5 text-[9px]" />
            <span className="truncate">{sel.name}</span>
          </span>
        ) : (
          <span className="text-muted-foreground">Tous les comptes</span>
        )}
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>Tous les comptes</SelectItem>
        {accounts.map((a) => (
          <SelectItem key={a.id} value={String(a.id)} className={`py-1.5 ${a.is_active ? "" : "opacity-60"}`}>
            <span className="flex items-center gap-2">
              <AccountTile account={a} className="size-5 text-[9px]" />
              <span className="flex flex-col items-start leading-tight">
                <span className="flex items-center gap-1.5 text-sm">
                  {a.name}
                  {!a.is_active && <ClosedBadge />}
                </span>
                <span className="text-[10px] text-muted-foreground">
                  {a.bank_name}{a.account_type ? ` · ${ACCOUNT_TYPE_LABELS[a.account_type] ?? a.account_type}` : ""}
                </span>
              </span>
            </span>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Rich category filter: colour dots, type tint, scope, indentation; parents are
 *  selectable (the backend expands a namespace to its sub-categories). */
function CategoryFilter({ value, onChange, categories, accountNames, accountFilter, width }: {
  value: string; onChange: (v: string) => void; categories: Category[]; accountNames: Record<number, string>; accountFilter: number | null; width: string;
}) {
  const [reveal, setReveal] = useState(false);
  const visible = accountFilter == null ? categories : categories.filter((c) => c.account_id == null || c.account_id === accountFilter);
  const ordered = orderCategoryTree(visible);
  const parentIds = new Set(visible.filter((c) => c.parent_id != null).map((c) => c.parent_id));
  const anyArchived = visible.some((c) => c.archived);
  const shown = ordered.filter(({ cat }) => reveal || !cat.archived || String(cat.id) === value);
  const tint = (c: Category) => c.is_income ? "text-emerald-600 dark:text-emerald-400" : c.expense_type === "fixed" ? "text-indigo-600 dark:text-indigo-400" : c.expense_type === "variable" ? "text-amber-600 dark:text-amber-400" : "";
  const scope = (c: Category) => c.account_id == null ? "Global" : accountNames[c.account_id] ?? "Compte";
  const selCat = /^\d+$/.test(value) ? categories.find((c) => c.id === Number(value)) : undefined;
  const sentinelLabel = value === CATEGORIZED ? "Catégorisées" : value === UNCAT ? "Sans catégorie" : "Toutes catégories";
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={`${width} h-9`}>
        {selCat ? (
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="size-2 shrink-0 rounded-full" style={{ background: selCat.color }} />
            <span className={`truncate ${tint(selCat)} ${selCat.archived ? "opacity-60" : ""}`}>{selCat.name}</span>
            {selCat.archived && <ArchivedBadge className="shrink-0" />}
          </span>
        ) : (
          <span className="truncate">{sentinelLabel}</span>
        )}
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>Toutes catégories</SelectItem>
        <SelectItem value={CATEGORIZED}>Catégorisées</SelectItem>
        <SelectItem value={UNCAT}>Sans catégorie</SelectItem>
        {shown.map(({ cat: c, child }) => {
          const isParent = parentIds.has(c.id);
          return (
            <SelectItem key={c.id} value={String(c.id)} className={`${child ? "pl-12" : ""} ${c.archived ? "opacity-60" : ""}`}>
              <span className={`flex items-center gap-2 ${tint(c)}`}>
                <span className="size-2 shrink-0 rounded-full" style={{ background: c.color }} />
                {c.name}
                {c.archived && <ArchivedBadge />}
                {isParent && <span className="rounded bg-muted px-1 text-[9px] font-normal text-muted-foreground">groupe</span>}
                {!child && <span className="text-[10px] font-normal text-muted-foreground">· {scope(c)}</span>}
              </span>
            </SelectItem>
          );
        })}
        {anyArchived && (
          <button type="button" onPointerDown={(e) => e.preventDefault()} onClick={() => setReveal((v) => !v)}
            className="mt-1 flex w-full items-center gap-1.5 border-t border-border px-2 py-1.5 text-left text-[11px] text-muted-foreground hover:text-foreground">
            <Archive className="size-3" /> {reveal ? "Masquer les archivées" : "Afficher les archivées"}
          </button>
        )}
      </SelectContent>
    </Select>
  );
}
