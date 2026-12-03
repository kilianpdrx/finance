/** Which account a bank file's review opens on, and what to say about it.
 *
 *  It used to open on the bank profile's last account, or failing that on the
 *  FIRST current account: on 2026-12-03 a UBS file (CHF) opened on a Crédit Mutuel
 *  account (EUR), its UBS-bound rules never ran and 39 rows went in uncategorised.
 *  Now: what the file itself shows (rows already in an account, a balance that
 *  continues) → the profile's memory, unless the file's currency contradicts it →
 *  NO account, and the user chooses. Never whatever was selected before. */
import type { SuggestedAccount } from "@/lib/api/upload";

export interface AccountLike {
  id: number;
  name: string;
  currency: string;
  bank_name?: string | null;
}

export type ImportAccountChoice =
  | { accountId: string; reason: "evidence"; evidence: SuggestedAccount }
  | { accountId: string; reason: "remembered" }
  | { accountId: ""; reason: "none" };

export function chooseImportAccount(opts: {
  suggested?: SuggestedAccount | null;
  remembered?: number | null;
  fileCurrency?: string | null;
  accounts: AccountLike[];
}): ImportAccountChoice {
  const { suggested, remembered, fileCurrency, accounts } = opts;
  if (suggested && accounts.some((a) => a.id === suggested.account_id)) {
    return { accountId: String(suggested.account_id), reason: "evidence", evidence: suggested };
  }
  const memory = remembered != null ? accounts.find((a) => a.id === remembered) : undefined;
  if (memory && (!fileCurrency || memory.currency === fileCurrency)) {
    return { accountId: String(memory.id), reason: "remembered" };
  }
  return { accountId: "", reason: "none" };
}

/** The line under « Compte destination »: why this account (or why none). Said
 *  only for the account the choice made — once the user picks another, it is theirs. */
export function accountHint(choice: ImportAccountChoice | null, selected: string, accounts: AccountLike[], profileName?: string | null): string | null {
  if (!choice) return null;
  if (choice.reason === "none") {
    return selected ? null : "Choisissez le compte de destination : rien dans le fichier ne l'indique.";
  }
  if (choice.accountId !== selected) return null;
  const name = accounts.find((a) => String(a.id) === selected)?.name ?? "ce compte";
  if (choice.reason === "evidence") {
    const n = choice.evidence.duplicates;
    if (n > 0) return `${n} ligne${n > 1 ? "s" : ""} de ce fichier ${n > 1 ? "sont" : "est"} déjà dans ${name}.`;
    return `Le solde du fichier reprend là où ${name} s'arrête.`;
  }
  return profileName ? `Les fichiers ${profileName} sont allés dans ${name} la dernière fois.` : `Ce type de fichier est allé dans ${name} la dernière fois.`;
}

const norm = (s: string) => s.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();

/** Said beside « Importer », never blocking: a file can legitimately go elsewhere. */
export function importWarnings(opts: {
  fileCurrency?: string | null;
  account?: AccountLike | null;
  profileName?: string | null;
}): string[] {
  const { fileCurrency, account, profileName } = opts;
  if (!account) return [];
  const out: string[] = [];
  if (fileCurrency && account.currency && fileCurrency !== account.currency) {
    out.push(`Ce fichier est en ${fileCurrency} ; ${account.name} est en ${account.currency}.`);
  }
  // A saved bank profile whose name the account's bank does not share (UBS vs Crédit Mutuel).
  if (profileName && account.bank_name) {
    const p = norm(profileName);
    const b = norm(account.bank_name);
    if (p && b && !p.includes(b) && !b.includes(p)) out.push(`Fichier ${profileName}, compte ${account.bank_name}.`);
  }
  return out;
}
