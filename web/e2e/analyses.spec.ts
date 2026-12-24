import { test, expect, expectAppReady, useProfile } from "./fixtures";

/**
 * Analyses speak the selected accounts' currency: one CHF account alone is shown
 * in CHF, untouched — as the budget table does — not converted into the base
 * currency and labelled €.
 */
const pad = (n: number) => String(n).padStart(2, "0");
const now = new Date();
const thisMonth = `${now.getFullYear()}-${pad(now.getMonth() + 1)}`;

test.describe("Analyses", () => {
  test("un compte en CHF sélectionné seul s'affiche en CHF", async ({ page, api }) => {
    const profile = await api.createProfile("Analyses CHF E2E");
    api.profileId = profile.id;
    try {
      await api.createAccount({ name: "Konto EUR", bank_name: "Bank A", currency: "EUR" });
      const chf = await api.createAccount({ name: "UBS Courant", bank_name: "UBS", currency: "CHF" });
      await api.importCsv(chf.id, ["Date;Libelle;Montant", `${thisMonth}-01;COOP ZURICH HB;-142,50`].join("\n") + "\n");
      const [coop] = await api.transactions({ search: "COOP" });
      await api.setCategory(coop.id, "Alimentation");

      await useProfile(page, profile.id);
      await page.goto("/analyses");
      await expectAppReady(page);
      await page.getByRole("button", { name: "UBS Courant", exact: true }).click();
      const row = page.getByRole("row", { name: /Alimentation/ }).first();
      await expect(row).toContainText(/143\sCHF|142,50\sCHF/);
      await expect(row).not.toContainText("€");
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  test("le détail d'une catégorie demande ses plus grosses transactions", async ({ page, api }) => {
    const profile = await api.createProfile("Analyses détail E2E");
    api.profileId = profile.id;
    try {
      const account = await api.createAccount({ name: "Compte courant", bank_name: "Bank A" });
      await api.importCsv(account.id, ["Date;Libelle;Montant",
        `${thisMonth}-01;COOP GRANDE;-142,50`, `${thisMonth}-01;COOP PETITE;-12,00`].join("\n") + "\n");
      for (const t of await api.transactions({ search: "COOP" })) await api.setCategory(t.id, "Alimentation");

      await useProfile(page, profile.id);
      await page.goto("/analyses");
      await expectAppReady(page);
      const asked = page.waitForRequest((r) => new URL(r.url()).pathname.endsWith("/api/transactions") && r.url().includes("category_id="));
      await page.getByRole("button", { name: "Alimentation", exact: true }).click();
      const params = new URL((await asked).url()).searchParams;
      expect([params.get("sort_by"), params.get("sort_dir"), params.get("limit")]).toEqual(["amount", "desc", "20"]);
      await expect(page.getByText(/COOP (GRANDE|PETITE)/).first()).toHaveText(/GRANDE/);
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  test("le donut donne à une catégorie la même couleur que le tableau", async ({ page, api }) => {
    const profile = await api.createProfile("Analyses couleurs E2E");
    api.profileId = profile.id;
    try {
      const account = await api.createAccount({ name: "Compte courant", bank_name: "Bank A" });
      await api.importCsv(account.id, ["Date;Libelle;Montant",
        `${thisMonth}-01;GARAGE DU PORT;-900,00`, `${thisMonth}-01;EPICERIE DU COIN;-80,00`].join("\n") + "\n");
      const [garage] = await api.transactions({ search: "GARAGE" });
      const [epicerie] = await api.transactions({ search: "EPICERIE" });
      await api.setCategory(garage.id, "Transport");
      await api.setCategory(epicerie.id, "Alimentation");

      await useProfile(page, profile.id);
      await page.goto("/analyses");
      await expectAppReady(page);
      const colorOf = (el: Element) => getComputedStyle(el).backgroundColor;
      for (const name of ["Transport", "Alimentation"]) {
        const inTable = page.getByRole("row", { name: new RegExp(name) }).first().locator("span.rounded-full").first();
        const inLegend = page.locator("main li", { hasText: name }).first().locator("span.rounded-full").first();
        await expect(inLegend).toBeVisible();
        expect(await inLegend.evaluate(colorOf)).toBe(await inTable.evaluate(colorOf));
      }
    } finally {
      await api.deleteProfile(profile.id);
    }
  });
});
