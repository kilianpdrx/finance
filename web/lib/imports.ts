/** Imports as Transactions → Imports and the importer's last screen show them. */

/** The API stores an import's time in UTC without saying so (« 2026-12-03T17:48:00 »):
 *  read it as UTC, so it shows in the user's own time. */
export function utc(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
}

/** What undoing an import takes away, said before it happens. `edited`: rows
 *  changed by hand since the import (a chosen category, « vérifié »), whose
 *  changes go with them. */
export function undoImportMessage(b: { transactions: number; filename?: string | null; account_name: string; edited?: number }): string {
  const n = b.transactions;
  const what = `${n} transaction${n > 1 ? "s" : ""}${b.filename ? ` de ${b.filename}` : ""}`;
  const edited = b.edited ?? 0;
  const lost = edited > 0
    ? ` Dont ${edited} modifiée${edited > 1 ? "s" : ""} à la main depuis l'import : ${edited > 1 ? "ces changements seront perdus" : "ce changement sera perdu"}.`
    : "";
  return `${what} ${n > 1 ? "seront retirées" : "sera retirée"} de ${b.account_name}.${lost} Vous pourrez réimporter le fichier.`;
}
