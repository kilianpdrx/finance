"use client";

import { useState } from "react";
import { toast } from "sonner";
import { ChevronLeft, ChevronRight, PiggyBank, Settings2, StickyNote, X } from "lucide-react";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { useBudgetPlan, useBudgetPlanMutations, useCategories, usePlannedExpenseMutations, type Category } from "@/lib/api/hooks";
import {
  AMOUNT_LABEL, DONE_LABEL, amountToCents, centsToAmount, detailDiffers, envelopeSelection, monthPace, monthPhrase,
  monthTitle, planInForce, planMonths, planTotals, type Envelope,
} from "@/lib/budget-plan";
import { formatCents, formatMonthLabel } from "@/lib/format";
import { cn } from "@/lib/utils";
import { EnvelopeBar } from "./envelope-bar";
import { PlanEditor, type PlanEditorView } from "./plan-editor";
import { CellTransactions } from "@/components/budget/cell-transactions";
import { UnplannedSuggestions } from "./unplanned-suggestions";

const ROW = "grid grid-cols-1 items-center gap-x-5 gap-y-2 md:grid-cols-[minmax(0,1.3fr)_13rem_minmax(0,1.6fr)]";

/** The plan of one account, read against one month — the current one unless
 *  another is picked: a few lines to check at a glance, each of which unfolds
 *  into its categories. Set once in the editor; an amount can also be changed
 *  in place, from the current month only, and then applies from it on. */
export function PlanTab({ accountId, accountName }: { accountId: number; accountName: string }) {
  // The month shown; null: the current one. The editor always edits the plan
  // as it stands this month, whatever month is being looked at.
  const [month, setMonth] = useState<string | null>(null);
  const { data: current, isLoading } = useBudgetPlan(accountId);
  const { data: shown, isPlaceholderData: switching } = useBudgetPlan(accountId, month ?? undefined, { keepPrevious: true });
  const { data: categories = [] } = useCategories();
  // The editor, and the view it opens on (null: closed).
  const [editing, setEditing] = useState<PlanEditorView | null>(null);
  const [unfolded, setUnfolded] = useState<Set<number>>(new Set());
  // The envelope whose transactions of the month are listed under the plan.
  const [picked, setPicked] = useState<number | null>(null);

  if (isLoading || !current) return <Skeleton className="h-80 w-full rounded-2xl" />;

  const currency = current.currency;
  const editor = (
    <PlanEditor open={editing !== null} onOpenChange={(v) => { if (!v) setEditing(null); }} initialView={editing ?? "envelopes"}
      accountId={accountId} accountName={accountName} currency={currency} plan={current} />
  );

  if (!current.exists) {
    return (
      <>
        <Card>
          <EmptyState
            icon={PiggyBank}
            title="Pas encore de plan pour ce compte"
            description="L'application propose une première répartition à partir des 12 derniers mois de ce compte. Vous l'ajustez, puis vous l'enregistrez."
            action={<Button onClick={() => setEditing("envelopes")}>Créer mon plan</Button>}
          />
        </Card>
        {editor}
      </>
    );
  }

  const plan = shown ?? current;
  const thisMonth = current.month;
  const isCurrent = plan.month === thisMonth;
  const when = monthPhrase(plan.month, thisMonth);
  const inForce = planInForce(plan.envelopes);
  const pace = monthPace(plan.month, new Date());
  const pickedEnvelope = plan.envelopes.find((e) => e.id != null && e.id === picked) ?? null;
  const totals = planTotals(plan.envelopes);
  const byId = new Map(categories.map((c) => [c.id, c]));
  const names = (ids: number[]) => ids.map((id) => byId.get(id)?.name).filter(Boolean).join(", ");
  const toggle = (id: number) => setUnfolded((open) => { const next = new Set(open); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const hasProvision = plan.envelopes.some((e) => e.kind === "unplanned");
  const tiles: { label: string; value: number; tone?: string; signed?: boolean }[] = [
    { label: "Revenus attendus", value: totals.income },
    { label: "Dépenses plafonnées", value: totals.ceilings },
    ...(totals.goals > 0 ? [{ label: "À investir au moins", value: totals.goals }] : []),
    ...(totals.provision > 0 ? [{ label: "Provision imprévus", value: totals.provision }] : []),
    { label: "Non affecté", value: totals.unassigned, tone: totals.unassigned < 0 ? "text-negative" : "text-positive", signed: true },
  ];

  return (
    <div className="space-y-4">
      {/* Before the plan, there is no amount to add up: no tile rather than zeros. */}
      {inForce && <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        {tiles.map((t) => (
          <div key={t.label} className="rounded-xl bg-muted/50 px-4 py-3">
            <p className="text-xs text-muted-foreground">{t.label}</p>
            <p className={cn("nums blurable text-lg font-semibold", t.tone)}>{formatCents(t.value, currency, { sign: t.signed })}</p>
          </div>
        ))}
      </div>}
      {inForce && totals.unassigned < 0 && (
        <p className="text-xs text-negative">Ce plan prévoit de dépenser plus qu&apos;il ne rentre.</p>
      )}

      {plan.note && (
        <button type="button" onClick={() => setEditing("envelopes")} title="Modifier dans le plan"
          className="flex w-full items-start gap-2.5 rounded-xl border border-border bg-muted/30 px-4 py-3 text-left text-sm hover:border-brand">
          <StickyNote className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          <span className="whitespace-pre-wrap">{plan.note}</span>
        </button>
      )}

      <Card>
        <CardHeader className="flex flex-row items-start justify-between gap-3 space-y-0 max-sm:flex-wrap">
          <div className="min-w-0">
            {/* The month asked for, not the one on screen: while it loads, the previous one stays shown. */}
            <MonthPicker value={month ?? thisMonth} current={thisMonth} onChange={(m) => setMonth(m === thisMonth ? null : m)}
              months={planMonths(thisMonth, current.first_month, current.start_month)} />
            {!inForce ? (
              <p className="mt-1 text-xs text-muted-foreground">
                Pas de plan en vigueur {when}
                {plan.start_month && plan.month < plan.start_month
                  ? ` : il commence ${monthPhrase(plan.start_month, thisMonth)}`
                  : " : aucune enveloppe n'avait encore de montant"}
                . Voici ce qui s&apos;est passé, sans montant à comparer.
              </p>
            ) : plan.start_month && (
              <p className="mt-1 text-xs text-muted-foreground">En vigueur depuis {formatMonthLabel(plan.start_month, { withYear: true })}</p>
            )}
            {!isCurrent && inForce && (
              <p className="mt-0.5 text-xs text-muted-foreground">Les montants prévus {when}. Pour les changer, revenez au mois en cours.</p>
            )}
          </div>
          <Button variant="outline" size="sm" className="shrink-0" onClick={() => setEditing("envelopes")}><Settings2 className="size-4" /> Modifier le plan</Button>
        </CardHeader>
        <CardContent className={cn("px-0 pb-2 transition-opacity", switching && "opacity-60")} aria-busy={switching}>
          <ul aria-label="Enveloppes" className="divide-y divide-border">
            {plan.envelopes.map((e) => {
              const open = e.id != null && unfolded.has(e.id);
              const foldable = e.id != null && (e.categories.length > 0 || e.lines.length > 0 || !!e.note);
              return (
                <li key={e.id}>
                  <div className={cn(ROW, "px-5 py-3", e.id != null && e.id === picked && "bg-muted/50")}>
                    <div className="flex min-w-0 items-start gap-1.5">
                      {foldable ? (
                        <button type="button" aria-expanded={open} aria-label={`Détail de ${e.name}`} onClick={() => toggle(e.id!)}
                          className="-ml-1 mt-0.5 shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground">
                          <ChevronRight className={cn("size-4 transition-transform", open && "rotate-90")} />
                        </button>
                      ) : <span className="w-4 shrink-0" />}
                      <div className="min-w-0">
                        <button type="button" disabled={e.id == null} onClick={() => setPicked(picked === e.id ? null : e.id ?? null)}
                          aria-pressed={e.id === picked} title="Voir ses transactions du mois"
                          className="block max-w-full truncate text-left text-sm font-medium hover:text-brand hover:underline disabled:hover:no-underline">
                          {e.name}
                        </button>
                        <p className="truncate text-xs text-muted-foreground" title={names(e.category_ids)}>
                          {e.kind === "unplanned"
                            ? "les dépenses marquées « imprévu »"
                            : `${e.category_ids.length} catégorie${e.category_ids.length > 1 ? "s" : ""}`}
                          {e.kind !== "unplanned" && e.typical_cents != null && <> · mois type <span className="nums blurable">{formatCents(e.typical_cents, currency)}</span></>}
                        </p>
                        {e.note && !open && (
                          <p className="flex items-center gap-1 truncate text-xs text-muted-foreground" title={e.note}>
                            <StickyNote className="size-3 shrink-0" /><span className="truncate">{e.note}</span>
                          </p>
                        )}
                      </div>
                    </div>
                    <AmountCell envelope={e} currency={currency} month={plan.month} editable={isCurrent} when={when} byId={byId}
                      onOpenDetail={() => setEditing("sheet")} />
                    <div className="min-w-0">
                      {e.in_force ? (
                        <EnvelopeBar kind={e.kind} realised={e.realised_cents} target={e.amount_cents} pace={pace} currency={currency} />
                      ) : (
                        <p className="flex items-baseline justify-between gap-2 text-xs text-muted-foreground">
                          <span className="nums blurable">{formatCents(e.realised_cents, currency)} {DONE_LABEL[e.kind]}</span>
                          <span className="shrink-0">rien de prévu {isCurrent ? "ce mois-ci" : "ce mois-là"}</span>
                        </p>
                      )}
                      {/* Since January — not for a month to come (it would count provisions not set aside
                          yet), nor before the provision existed (nothing was). */}
                      {e.kind === "unplanned" && e.in_force && e.ytd_provision_cents != null && plan.month <= thisMonth && (
                        <p className="mt-1 text-xs text-muted-foreground">
                          Depuis janvier : <span className="nums blurable">{formatCents(e.ytd_provision_cents, currency)}</span> mis de côté,{" "}
                          <span className={cn("nums blurable", (e.ytd_realised_cents ?? 0) > e.ytd_provision_cents && "font-medium text-negative")}>
                            {formatCents(e.ytd_realised_cents ?? 0, currency)}
                          </span> d&apos;imprévus.
                        </p>
                      )}
                    </div>
                  </div>
                  {open && <CategoryLines envelope={e} byId={byId} pace={pace} currency={currency} when={when} isCurrent={isCurrent} />}
                </li>
              );
            })}

            {!hasProvision && plan.unplanned_cents > 0 && (
              <li className="flex flex-wrap items-baseline justify-between gap-2 px-5 py-3 text-sm">
                <span>Imprévus <span className="text-xs text-muted-foreground">· sans provision</span></span>
                <span className="nums blurable text-muted-foreground">{formatCents(plan.unplanned_cents, currency)} {when}</span>
              </li>
            )}

            {(plan.outside_spent_cents > 0 || plan.outside_received_cents > 0) && (
              <li className="flex flex-wrap items-baseline justify-between gap-2 px-5 py-3 text-sm text-muted-foreground">
                <span title={names(plan.outside_category_ids)}>
                  Hors enveloppes
                  <span className="text-xs"> · ce qu&apos;aucune enveloppe ne couvre{plan.outside_category_ids.length > 0 && ` (${names(plan.outside_category_ids)})`}</span>
                </span>
                <span className="nums blurable">
                  {plan.outside_spent_cents > 0 && <>{formatCents(plan.outside_spent_cents, currency)} dépensés</>}
                  {plan.outside_spent_cents > 0 && plan.outside_received_cents > 0 && " · "}
                  {plan.outside_received_cents > 0 && <>{formatCents(plan.outside_received_cents, currency)} reçus</>}
                </span>
              </li>
            )}
          </ul>
        </CardContent>
      </Card>

      {pickedEnvelope && (
        <CellTransactions
          // As the plan counts them: a marked expense belongs to the provision, not its envelope.
          selection={envelopeSelection(
            { rowKey: `envelope-${pickedEnvelope.id}`, name: pickedEnvelope.name, kind: pickedEnvelope.kind, categoryIds: pickedEnvelope.category_ids },
            plan.month,
          )}
          amounts={{ value_cents: pickedEnvelope.realised_cents, actual_cents: pickedEnvelope.realised_cents }}
          accountId={accountId} accountIds={null} currency={currency} onClose={() => setPicked(null)}
        />
      )}

      <UnplannedSuggestions accountId={accountId} currency={currency} />
      {editor}
    </div>
  );
}

/** An envelope, category by category: what each one did that month, against
 *  its own amount when the envelope is planned line by line, against its
 *  typical month otherwise. Then its sub-lines — planned only: no category says
 *  what went into them — and its note in full. The detail is today's (lines are
 *  not versioned); a month before the plan compares nothing. */
function CategoryLines({ envelope, byId, pace, currency, when, isCurrent }: {
  envelope: Envelope; byId: Map<number, Category>; pace: number; currency: string; when: string; isCurrent: boolean;
}) {
  const lines = [...envelope.categories].sort((a, b) => (byId.get(a.category_id)?.name ?? "").localeCompare(byId.get(b.category_id)?.name ?? ""));
  return (
    <div className="space-y-2 border-t border-border/60 bg-muted/30 px-5 py-3">
    {detailDiffers(envelope) && (
      <p className="pl-5 text-xs text-muted-foreground">
        Le détail ci-dessous est celui d&apos;aujourd&apos;hui ; {when}, l&apos;enveloppe prévoyait{" "}
        <span className="nums blurable">{formatCents(envelope.amount_cents, currency)}</span>.
      </p>
    )}
    {envelope.note && (
      <p className="flex items-start gap-1.5 pl-5 text-xs text-muted-foreground">
        <StickyNote className="mt-0.5 size-3 shrink-0" /><span className="whitespace-pre-wrap">{envelope.note}</span>
      </p>
    )}
    <ul aria-label={`Catégories de ${envelope.name}`} className="space-y-2">
      {lines.map((line) => {
        const category = byId.get(line.category_id);
        const target = envelope.in_force ? line.amount_cents : null;
        return (
          <li key={line.category_id} className={cn(ROW, "text-sm")}>
            <p className="flex min-w-0 items-center gap-2 pl-5">
              <span className="size-2 shrink-0 rounded-full" style={{ background: category?.color }} />
              <span className="truncate">{category?.name ?? "Catégorie"}</span>
            </p>
            <p className="nums blurable px-1 text-left text-sm md:text-right">
              {target != null ? formatCents(target, currency) : <span className="text-muted-foreground">—</span>}
              {line.planned_cents > 0 && (
                <span className="block whitespace-nowrap text-[11px] text-muted-foreground">{formatCents(line.planned_cents, currency)} planifiés {when}</span>
              )}
            </p>
            {target != null ? (
              <EnvelopeBar compact kind={envelope.kind} realised={line.realised_cents} target={target} pace={pace} currency={currency} />
            ) : (
              <p className="flex items-baseline justify-between gap-2 text-xs text-muted-foreground">
                <span className="nums blurable">{formatCents(line.realised_cents, currency)} {DONE_LABEL[envelope.kind]}</span>
                {line.typical_cents != null && <span className="nums blurable shrink-0">mois type {formatCents(line.typical_cents, currency)}</span>}
              </p>
            )}
          </li>
        );
      })}
      {envelope.lines.map((line) => (
        <li key={line.id ?? line.name} className={cn(ROW, "text-sm")}>
          <p className="flex min-w-0 items-center gap-2 pl-5">
            <span className="size-2 shrink-0 rounded-full border border-muted-foreground" aria-hidden />
            <span className="truncate">{line.name}</span>
          </p>
          <p className="nums blurable px-1 text-left text-sm md:text-right">
            {envelope.in_force ? formatCents(line.amount_cents, currency) : <span className="text-muted-foreground">—</span>}
          </p>
          <p className="text-xs text-muted-foreground">{isCurrent ? "prévu" : "prévu aujourd'hui"}, non suivi par catégorie</p>
        </li>
      ))}
    </ul>
    </div>
  );
}

/** The planned amount. One figure: editable in place, saved on Enter or on
 *  leaving the field; it then applies from the current month on (past months
 *  keep theirs). The sum of per-category lines: changed in the editor's sheet.
 *  Another month shows its own amount, read-only — and none before the plan. */
function AmountCell({ envelope, currency, month, editable, when, byId, onOpenDetail }: {
  envelope: Envelope; currency: string; month: string; editable: boolean; when: string; byId: Map<number, Category>; onOpenDetail: () => void;
}) {
  const { setAmount } = useBudgetPlanMutations();
  const [text, setText] = useState<string | null>(null);   // null = not being edited

  const commit = () => {
    if (text === null) return;
    const cents = amountToCents(text);
    setText(null);
    if (envelope.id == null || cents === envelope.amount_cents) return;
    setAmount.mutate({ envelopeId: envelope.id, amountCents: cents }, {
      onSuccess: () => toast.success(`${envelope.name} : ${formatCents(cents, currency)} par mois, à partir de ce mois-ci`),
      onError: (e) => toast.error(e instanceof Error ? e.message : "Erreur"),
    });
  };

  return (
    <div className="text-left md:text-right">
      {!envelope.in_force ? (
        <p className="px-1 text-sm font-semibold text-muted-foreground" title={`Aucun montant prévu ${when}`}>—</p>
      ) : !editable ? (
        <p className="nums blurable px-1 text-sm font-semibold" title={`Montant prévu ${when}`}>{formatCents(envelope.amount_cents, currency)}</p>
      ) : envelope.detailed ? (
        <button type="button" title="La somme de ses lignes — modifier le détail" onClick={onOpenDetail}
          className="nums blurable rounded px-1 text-sm font-semibold hover:bg-muted">
          {formatCents(envelope.amount_cents, currency)}
        </button>
      ) : text === null ? (
        <button type="button" title="Changer le montant (à partir de ce mois-ci)" onClick={() => setText(centsToAmount(envelope.amount_cents))}
          className="nums blurable rounded px-1 text-sm font-semibold hover:bg-muted">
          {formatCents(envelope.amount_cents, currency)}
        </button>
      ) : (
        <Input autoFocus inputMode="decimal" aria-label={`Montant mensuel de ${envelope.name}`} value={text}
          onChange={(e) => setText(e.target.value)} onBlur={commit}
          onKeyDown={(e) => { if (e.key === "Enter") commit(); if (e.key === "Escape") setText(null); }}
          className="nums ml-auto h-8 w-28 text-right" />
      )}
      <p className="whitespace-nowrap px-1 text-[11px] text-muted-foreground">
        {envelope.in_force ? <>{AMOUNT_LABEL[envelope.kind]} / mois{envelope.detailed && " · détaillé"}</> : "pas encore de montant"}
      </p>
      {envelope.planned_cents > 0 && (
        <p className="whitespace-nowrap px-1 text-[11px] text-muted-foreground"><PlannedEntries envelope={envelope} currency={currency} month={month} when={when} byId={byId} /></p>
      )}
    </div>
  );
}

/** « 310 € planifiés ce mois-ci », and where it comes from: the « Planifier »
 *  entries of the month in this envelope's categories. A NOTE — it is in no
 *  amount and no total of the plan (see `Envelope.planned` in the API). Listed
 *  because nothing else shows them all: the budget table hides one once it is
 *  confirmed. Each can be withdrawn here. */
function PlannedEntries({ envelope, currency, month, when, byId }: { envelope: Envelope; currency: string; month: string; when: string; byId: Map<number, Category> }) {
  const { remove } = usePlannedExpenseMutations();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="nums blurable underline decoration-dotted underline-offset-2 hover:text-foreground">
          {formatCents(envelope.planned_cents, currency)} planifiés {when}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 space-y-3 text-left">
        <p className="text-sm font-semibold text-foreground">Planifié pour {formatMonthLabel(month, { withYear: true })}</p>
        <p className="text-xs text-muted-foreground">
          Saisi avec « Planifier » dans le tableau du budget, pour ce mois et sur ce compte. C&apos;est un rappel :
          il ne change ni le montant de l&apos;enveloppe, ni les totaux du plan.
        </p>
        <ul aria-label="Dépenses planifiées" className="space-y-1.5">
          {envelope.planned.map((entry) => {
            const category = byId.get(entry.category_id);
            return (
              <li key={entry.id} className="flex items-center gap-2 text-sm">
                <span className="size-2 shrink-0 rounded-full" style={{ background: category?.color }} />
                <span className="min-w-0 flex-1 truncate">{category?.name ?? "Catégorie"}</span>
                <span className="nums blurable shrink-0 font-medium">{formatCents(entry.amount_cents, currency)}</span>
                <Button variant="ghost" size="icon" className="size-6 shrink-0 text-muted-foreground hover:text-negative"
                  aria-label={`Retirer la dépense planifiée de ${category?.name ?? "cette catégorie"}`} disabled={remove.isPending}
                  onClick={() => remove.mutate(entry.id, {
                    onSuccess: () => toast.success("Dépense planifiée retirée"),
                    onError: (e) => toast.error(e instanceof Error ? e.message : "Erreur"),
                  })}>
                  <X className="size-3.5" />
                </Button>
              </li>
            );
          })}
        </ul>
        <p className="text-[11px] text-muted-foreground">Retirer une ligne la supprime aussi du tableau du budget.</p>
      </PopoverContent>
    </Popover>
  );
}

/** Which month the plan is read against: the previous and next ones, or any
 *  from the list, and back to the current one. */
function MonthPicker({ value, months, current, onChange }: { value: string; months: string[]; current: string; onChange: (month: string) => void }) {
  const i = months.indexOf(value);
  return (
    <div className="flex items-center gap-1 max-sm:flex-wrap max-sm:[&>button]:shrink-0">
      <Button variant="ghost" size="icon" className="size-8" aria-label="Mois précédent" disabled={i <= 0} onClick={() => onChange(months[i - 1])}>
        <ChevronLeft className="size-4" />
      </Button>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger aria-label="Mois affiché" className="h-9 w-auto gap-2 text-base font-semibold">
          <SelectValue>{monthTitle(value)}</SelectValue>
        </SelectTrigger>
        <SelectContent className="max-h-80">
          {months.map((m) => (
            <SelectItem key={m} value={m}>
              {monthTitle(m)}{m === current && <span className="text-muted-foreground"> · ce mois-ci</span>}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Button variant="ghost" size="icon" className="size-8" aria-label="Mois suivant" disabled={i < 0 || i >= months.length - 1} onClick={() => onChange(months[i + 1])}>
        <ChevronRight className="size-4" />
      </Button>
      {value !== current && (
        <Button variant="ghost" size="sm" className="h-8 px-2 text-brand" onClick={() => onChange(current)}>Revenir à ce mois-ci</Button>
      )}
    </div>
  );
}
