"use client";

import { Fragment, useState } from "react";
import { ChevronRight, Inbox, Undo2 } from "lucide-react";
import { format } from "date-fns";
import { fr } from "date-fns/locale";
import { toast } from "sonner";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { Table, TableHeader, TableBody, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { CategorySelect } from "@/components/transactions/category-select";
import { CategorySourceBadge } from "@/components/transactions/category-source-badge";
import {
  useImportBatches, useTransactionMutations, useTransactions, useUndoImport,
  type Category, type ImportBatch,
} from "@/lib/api/hooks";
import { formatCents } from "@/lib/format";
import { undoImportMessage, utc } from "@/lib/imports";

const PAGE = 20;

/** The « Imports » tab of the Transactions page: one line per import (the file,
 *  the account it went to, what is left of it), unfolding into its rows, and the
 *  way back — an import undone as a whole, never by picking rows out of an
 *  account that has its own transactions on the same days. */
export function ImportsPanel({
  accountId,
  categories,
  accountNames,
}: {
  /** One account, or null for all of them (the page's shared filter). */
  accountId: number | null;
  categories: Category[];
  accountNames: Record<number, string>;
}) {
  const [limit, setLimit] = useState(PAGE);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const { data, isLoading } = useImportBatches(accountId == null ? null : String(accountId), limit);
  const undo = useUndoImport();
  const confirm = useConfirm();
  const items = data?.items ?? [];
  const toggle = (id: number) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const undoBatch = async (b: ImportBatch) => {
    const ok = await confirm({
      title: "Annuler cet import ?",
      description: undoImportMessage(b),
      confirmLabel: "Annuler l'import",
      destructive: true,
    });
    if (!ok) return;
    undo.mutate(b.id, {
      onSuccess: (r) => toast.success(`${r.removed} transaction${r.removed > 1 ? "s" : ""} retirée${r.removed > 1 ? "s" : ""} — vous pouvez réimporter ${b.filename ?? "le fichier"}.`),
      onError: (e) => toast.error(e instanceof Error ? e.message : "Erreur"),
    });
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          Chaque import, avec le compte où il est allé et ce qu&apos;il en reste. Un import mal dirigé s&apos;annule en entier, puis le fichier se réimporte.
        </p>
        {items[0] && (
          <Button variant="outline" size="sm" className="gap-1.5" disabled={undo.isPending} onClick={() => undoBatch(items[0])}>
            <Undo2 className="size-3.5" /> Annuler le dernier import
          </Button>
        )}
      </div>

      {isLoading ? (
        <Card className="p-4"><Skeleton className="h-64 w-full" /></Card>
      ) : items.length === 0 ? (
        <Card><EmptyState icon={Inbox} title="Aucun import" description="Les fichiers importés depuis la page Importer apparaissent ici." /></Card>
      ) : (
        <Card className="overflow-hidden p-0">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Import</TableHead>
                <TableHead className="max-md:hidden">Compte</TableHead>
                <TableHead className="text-right">Lignes</TableHead>
                <TableHead className="text-right max-md:hidden">Classées</TableHead>
                <TableHead className="md:w-44" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((b, i) => {
                const isOpen = open.has(b.id);
                return (
                  <Fragment key={b.id}>
                    <TableRow className="group cursor-pointer" onClick={() => toggle(b.id)}>
                      <TableCell>
                        <span className="flex items-center gap-1.5 max-md:flex-wrap">
                          <button type="button" aria-expanded={isOpen}
                            aria-label={`${isOpen ? "Masquer" : "Voir"} les transactions de ${b.filename ?? "cet import"}`}
                            onClick={(e) => { e.stopPropagation(); toggle(b.id); }}
                            className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground">
                            <ChevronRight className={`size-3.5 transition-transform ${isOpen ? "rotate-90" : ""}`} />
                          </button>
                          <span className="nums whitespace-nowrap text-muted-foreground">{format(utc(b.created_at), "dd/MM/yyyy HH:mm", { locale: fr })}</span>
                          <span className="truncate font-medium max-md:order-last max-md:basis-full max-md:whitespace-normal max-md:break-all max-md:pl-6">{b.filename ?? "Import"}</span>
                          {i === 0 && <span className="rounded-full bg-brand/15 px-2 py-0.5 text-[11px] font-medium text-brand">dernier</span>}
                        </span>
                        <span className="block pl-6 text-xs text-muted-foreground md:hidden">{b.account_name}, {b.categorized} classées</span>
                      </TableCell>
                      <TableCell className="text-muted-foreground max-md:hidden">
                        {b.account_name} <span className="text-xs">· {b.account_currency}</span>
                      </TableCell>
                      <TableCell className="nums text-right">{b.transactions}</TableCell>
                      <TableCell className="nums text-right max-md:hidden">
                        <span className={b.categorized === 0 ? "text-warning" : undefined}>{b.categorized}</span>
                      </TableCell>
                      <TableCell className="pr-2 text-right">
                        <Button variant="ghost" size="sm" className="gap-1.5 opacity-0 transition-opacity group-hover:opacity-100 no-hover:opacity-100 focus-visible:opacity-100"
                          disabled={undo.isPending}
                          onClick={(e) => { e.stopPropagation(); undoBatch(b); }}>
                          <Undo2 className="size-3.5" /> Annuler<span className="max-md:sr-only"> cet import</span>
                        </Button>
                      </TableCell>
                    </TableRow>
                    {isOpen && (
                      <TableRow className="hover:bg-transparent">
                        <TableCell colSpan={5} className="bg-muted/40 p-0">
                          <BatchRows batch={b} categories={categories} accountNames={accountNames} />
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
          {data && data.total > items.length && (
            <div className="border-t border-border p-2 text-center">
              <Button variant="ghost" size="sm" onClick={() => setLimit((l) => l + PAGE)}>Voir les imports plus anciens</Button>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}

/** An import's rows, fetched only once it is unfolded. The category can be set
 *  here as in the main list. */
function BatchRows({ batch, categories, accountNames }: { batch: ImportBatch; categories: Category[]; accountNames: Record<number, string> }) {
  const { data: rows = [], isLoading } = useTransactions({ import_batch_id: batch.id, limit: 500, sort_by: "date", sort_dir: "desc" });
  const mut = useTransactionMutations();
  if (isLoading) return <div className="p-4"><Skeleton className="h-24 w-full" /></div>;
  return (
    <ul aria-label={`Transactions de ${batch.filename ?? "cet import"}`} className="divide-y divide-border/60 py-1 pl-9 pr-4 text-xs max-md:pl-4">
      {rows.map((t) => (
        <li key={t.id} className="flex items-center gap-3 py-1 max-md:flex-wrap max-md:gap-y-0">
          <span className="nums w-20 shrink-0 whitespace-nowrap text-muted-foreground">{format(new Date(t.date), "dd/MM/yyyy")}</span>
          <span className="min-w-0 flex-1 truncate max-md:order-first max-md:basis-full" title={t.description}>{t.description}</span>
          <span className="flex min-w-0 items-center gap-1.5 max-md:flex-1 md:w-60 md:shrink-0">
            <CategorySelect
              value={t.category_id}
              categories={categories}
              accountId={t.account_id}
              accountNames={accountNames}
              className="h-7 min-w-0 flex-1 border-transparent bg-transparent text-xs shadow-none hover:border-border"
              onChange={(cid) => mut.update.mutate({ id: t.id, body: { category_id: cid } }, {
                onSuccess: () => toast.success("Catégorie mise à jour"),
                onError: (e) => toast.error(e instanceof Error ? e.message : "Erreur"),
              })}
            />
            <span className="flex shrink-0 md:w-12"><CategorySourceBadge source={t.category_source} showManual={false} /></span>
          </span>
          <span className={`nums blurable w-24 shrink-0 text-right font-medium ${t.is_debit ? "text-negative" : "text-positive"}`}>
            {t.is_debit ? "−" : "+"}{formatCents(t.amount_cents, t.currency, { decimals: 2 })}
          </span>
        </li>
      ))}
    </ul>
  );
}
