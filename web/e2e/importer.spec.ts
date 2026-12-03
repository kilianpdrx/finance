import { test, expect, expectAppReady, useProfile } from "./fixtures";

/**
 * The import preview runs the rules against the DESTINATION account: a rule
 * bound to one account fires once that account is chosen, and the bank's next
 * file opens on the account its files went to. Two current accounts, the first
 * one in EUR, a UBS one in CHF with a rule of its own.
 */
test.describe("Importer", () => {
  test("le choix du compte relance la prévisualisation, et la banque s'en souvient", async ({ page, api }) => {
    const profile = await api.createProfile("Import E2E");
    api.profileId = profile.id;
    try {
      await api.createAccount({ name: "Konto EUR", bank_name: "Bank A", currency: "EUR" });
      const ubs = await api.createAccount({ name: "UBS Courant", bank_name: "UBS", currency: "CHF" });
      await api.createContainsRule("Alimentation", "COOP", ubs.id);
      await api.saveBankProfile("UBS test");
      const csv = { name: "ubs.csv", mimeType: "text/csv", buffer: Buffer.from("Date;Libelle;Montant\n2026-10-03;COOP ZURICH HB;-42,50\n", "utf-8") };

      await useProfile(page, profile.id);
      await page.goto("/importer");
      await expectAppReady(page);
      await page.locator('input[type="file"]').setInputFiles(csv);
      await expect(page.getByText("Révision avant import")).toBeVisible();
      const row = page.getByRole("row", { name: /COOP ZURICH HB/ });
      // Nothing in the file points to an account yet: none is preselected (it used
      // to be the first current account), so the UBS rule does not apply, and the
      // import waits for a choice.
      await expect(page.getByText(/Choisissez le compte de destination/)).toBeVisible();
      await expect(page.getByRole("button", { name: /Importer 1 transaction/ })).toBeDisabled();
      await expect(row.getByRole("combobox")).not.toContainText("Alimentation");

      await page.getByRole("combobox").first().click();
      await page.getByRole("option", { name: /UBS Courant/ }).click();
      await expect(row.getByRole("combobox")).toContainText("Alimentation");
      await page.getByRole("button", { name: /Importer 1 transaction/ }).click();
      await expect(page.getByText(/importée/i).first()).toBeVisible();

      // The next file of this bank opens on the UBS account, rule applied.
      await page.goto("/importer");
      await expectAppReady(page);
      await page.locator('input[type="file"]').setInputFiles({ ...csv, buffer: Buffer.from("Date;Libelle;Montant\n2026-10-09;COOP BERN;-18,20\n", "utf-8") });
      await expect(page.getByText("Révision avant import")).toBeVisible();
      await expect(page.getByRole("combobox").first()).toContainText("UBS Courant");
      await expect(page.getByText("Les fichiers UBS test sont allés dans UBS Courant la dernière fois.")).toBeVisible();
      await expect(page.getByRole("row", { name: /COOP BERN/ }).getByRole("combobox")).toContainText("Alimentation");
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  /** 2026-12-03: a UBS file (CHF) went into a Crédit Mutuel account (EUR), none of
   *  its rows categorised, and nothing could take it back out. */
  test("un fichier en CHF visé vers un compte en EUR est signalé, et l'import s'annule", async ({ page, api }) => {
    const profile = await api.createProfile("Import annulé E2E");
    api.profileId = profile.id;
    try {
      const eur = await api.createAccount({ name: "Konto EUR", bank_name: "Bank A", currency: "EUR" });
      await api.createAccount({ name: "UBS Courant", bank_name: "UBS", currency: "CHF" });
      await api.saveBankProfile("UBS");
      const csv = { name: "ubs.csv", mimeType: "text/csv", buffer: Buffer.from("Date;Libelle;Montant;Devise\n2026-12-01;COOP ZURICH HB;-16,25;CHF\n", "utf-8") };

      await useProfile(page, profile.id);
      await page.goto("/importer");
      await expectAppReady(page);
      await page.locator('input[type="file"]').setInputFiles(csv);
      await expect(page.getByText("Révision avant import")).toBeVisible();
      await page.getByRole("combobox").first().click();
      await page.getByRole("option", { name: /Konto EUR/ }).click();
      const warning = page.getByRole("alert").filter({ hasText: "Ce fichier est en CHF" });
      await expect(warning).toContainText("Ce fichier est en CHF ; Konto EUR est en EUR.");
      await expect(warning).toContainText("Fichier UBS, compte Bank A.");

      // Imported anyway (the mistake), then taken back from the success screen.
      await page.getByRole("button", { name: /Importer 1 transaction/ }).click();
      await expect(page.getByText("dans Konto EUR (EUR)")).toBeVisible();
      await page.getByRole("button", { name: "Annuler cet import" }).click();
      const dialog = page.getByRole("dialog", { name: "Annuler cet import ?" });
      await expect(dialog).toContainText("1 transaction de ubs.csv sera retirée de Konto EUR.");
      await dialog.getByRole("button", { name: "Annuler l'import" }).click();
      await expect(page.getByText(/Import annulé : 1 transaction retirée/)).toBeVisible();
      expect((await api.transactions({ account_id: String(eur.id) })).length).toBe(0);
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  test("l'onglet Imports montre chaque import et annule le dernier", async ({ page, api }) => {
    const profile = await api.createProfile("Imports E2E");
    api.profileId = profile.id;
    try {
      const ubs = await api.createAccount({ name: "UBS Courant", bank_name: "UBS", currency: "CHF" });
      await api.importCsv(ubs.id, "Date;Libelle;Montant\n2026-11-30;MIGROS SIHLPOST;-9,40\n2026-12-02;KUNSTEISBAHN OERLIKON;-6,00\n");

      await useProfile(page, profile.id);
      await page.goto("/transactions?tab=imports");
      await expectAppReady(page);
      await expect(page.getByRole("tab", { name: "Imports" })).toHaveAttribute("data-state", "active");
      const line = page.getByRole("row", { name: /releve\.csv/ });
      await expect(line).toContainText("UBS Courant");
      await expect(line).toContainText("CHF");
      await expect(line).toContainText("dernier");
      await line.getByRole("button", { name: "Voir les transactions de releve.csv" }).click();
      const rows = page.getByRole("list", { name: "Transactions de releve.csv" });
      await expect(rows).toContainText("MIGROS SIHLPOST");
      await expect(rows).toContainText("KUNSTEISBAHN OERLIKON");

      await page.getByRole("button", { name: "Annuler le dernier import" }).click();
      const dialog = page.getByRole("dialog", { name: "Annuler cet import ?" });
      await expect(dialog).toContainText("2 transactions de releve.csv seront retirées de UBS Courant.");
      await dialog.getByRole("button", { name: "Annuler l'import" }).click();
      await expect(page.getByText("Aucun import")).toBeVisible();
      expect((await api.transactions({ account_id: String(ubs.id) })).length).toBe(0);
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  /** One bank, two accounts (Eurocompte and Livret Bleu share the Crédit Mutuel
   *  profile): each file opens on the account its rows are already in. */
  test("deux comptes d'une même banque reçoivent chacun leur fichier", async ({ page, api }) => {
    const profile = await api.createProfile("Deux comptes E2E");
    api.profileId = profile.id;
    try {
      const courant = await api.createAccount({ name: "Eurocompte", bank_name: "Crédit Mutuel", currency: "EUR" });
      const livret = await api.createAccount({ name: "Livret Bleu", bank_name: "Crédit Mutuel", currency: "EUR" });
      await api.saveBankProfile("Crédit Mutuel");
      await api.importCsv(courant.id, "Date;Libelle;Montant\n2026-11-28;LOYER;-900,00\n");
      await api.importCsv(livret.id, "Date;Libelle;Montant\n2026-11-30;INTERETS;3,10\n");

      await useProfile(page, profile.id);
      for (const [file, line, account] of [
        ["bleu.csv", "2026-11-30;INTERETS;3,10\n2026-12-02;VERSEMENT;50,00", "Livret Bleu"],
        ["eurocompte.csv", "2026-11-28;LOYER;-900,00\n2026-12-01;COOP;-16,25", "Eurocompte"],
      ]) {
        await page.goto("/importer");
        await expectAppReady(page);
        await page.locator('input[type="file"]').setInputFiles({ name: file, mimeType: "text/csv", buffer: Buffer.from(`Date;Libelle;Montant\n${line}\n`, "utf-8") });
        await expect(page.getByText("Révision avant import")).toBeVisible();
        await expect(page.getByRole("combobox").first()).toContainText(account);
        await expect(page.getByText(`1 ligne de ce fichier est déjà dans ${account}.`)).toBeVisible();
      }
    } finally {
      await api.deleteProfile(profile.id);
    }
  });
});
