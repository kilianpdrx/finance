import { describe, expect, it } from "vitest";
import { accountHint, chooseImportAccount, importWarnings, type AccountLike } from "./import-account";

const EURO: AccountLike = { id: 3, name: "Eurocompte", currency: "EUR", bank_name: "Crédit Mutuel" };
const BLEU: AccountLike = { id: 5, name: "Livret Bleu", currency: "EUR", bank_name: "Crédit Mutuel" };
const UBS: AccountLike = { id: 4, name: "UBS", currency: "CHF", bank_name: "UBS" };
const accounts = [EURO, UBS, BLEU];

describe("chooseImportAccount", () => {
  it("follows what the file shows first", () => {
    const c = chooseImportAccount({ suggested: { account_id: 5, duplicates: 2, balance: false }, remembered: 3, accounts });
    expect(c).toEqual({ accountId: "5", reason: "evidence", evidence: { account_id: 5, duplicates: 2, balance: false } });
  });

  it("then the account this bank's files went to last time", () => {
    expect(chooseImportAccount({ remembered: 4, fileCurrency: "CHF", accounts })).toEqual({ accountId: "4", reason: "remembered" });
  });

  it("not when the file's currency says otherwise: the UBS file must not open on Eurocompte again", () => {
    expect(chooseImportAccount({ remembered: 3, fileCurrency: "CHF", accounts })).toEqual({ accountId: "", reason: "none" });
  });

  it("opens on no account at all rather than a default — never the first current account", () => {
    expect(chooseImportAccount({ accounts })).toEqual({ accountId: "", reason: "none" });
    expect(chooseImportAccount({ remembered: 99, accounts }).reason).toBe("none");          // a deleted account
    expect(chooseImportAccount({ suggested: { account_id: 99, duplicates: 1, balance: false }, accounts }).reason).toBe("none");
  });
});

describe("accountHint", () => {
  it("says why the account was chosen", () => {
    const evidence = chooseImportAccount({ suggested: { account_id: 4, duplicates: 12, balance: false }, accounts });
    expect(accountHint(evidence, "4", accounts)).toBe("12 lignes de ce fichier sont déjà dans UBS.");
    const balance = chooseImportAccount({ suggested: { account_id: 4, duplicates: 0, balance: true }, accounts });
    expect(accountHint(balance, "4", accounts)).toBe("Le solde du fichier reprend là où UBS s'arrête.");
    const memory = chooseImportAccount({ remembered: 4, accounts });
    expect(accountHint(memory, "4", accounts, "UBS")).toBe("Les fichiers UBS sont allés dans UBS la dernière fois.");
  });

  it("asks for a choice when nothing points anywhere, and goes quiet once the user picks", () => {
    const none = chooseImportAccount({ accounts });
    expect(accountHint(none, "", accounts)).toMatch(/Choisissez le compte/);
    expect(accountHint(none, "3", accounts)).toBeNull();
    const evidence = chooseImportAccount({ suggested: { account_id: 4, duplicates: 1, balance: false }, accounts });
    expect(accountHint(evidence, "3", accounts)).toBeNull();
  });
});

describe("importWarnings", () => {
  it("says a CHF file is aimed at a EUR account, and a UBS file at a Crédit Mutuel one", () => {
    expect(importWarnings({ fileCurrency: "CHF", account: EURO, profileName: "UBS" })).toEqual([
      "Ce fichier est en CHF ; Eurocompte est en EUR.",
      "Fichier UBS, compte Crédit Mutuel.",
    ]);
  });

  it("is quiet when file and account agree, accents and case aside", () => {
    expect(importWarnings({ fileCurrency: "CHF", account: UBS, profileName: "UBS" })).toEqual([]);
    expect(importWarnings({ account: BLEU, profileName: "credit mutuel" })).toEqual([]);
    expect(importWarnings({ fileCurrency: "EUR", account: null, profileName: "UBS" })).toEqual([]);
  });
});
