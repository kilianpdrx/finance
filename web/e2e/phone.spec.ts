import { test, expect, expectAppReady, useProfile } from "./fixtures";

/**
 * The whole app on a phone: 390 px wide, a finger instead of a mouse. Two things
 * went wrong unseen on a laptop — rows of controls running past the edge, and
 * buttons that only a hovering mouse could reveal.
 */
test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

const pad = (n: number) => String(n).padStart(2, "0");
const now = new Date();
const firstOfMonth = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-01`;

test.describe("Sur un téléphone", () => {
  test("aucune page ne déborde, onglet par onglet", async ({ page, api }) => {
    const profile = await api.createProfile("Téléphone pages E2E");
    api.profileId = profile.id;
    try {
      const account = await api.createAccount({ name: "Compte courant", bank_name: "Bank A" });
      await api.importCsv(account.id, ["Date;Libelle;Montant", `${firstOfMonth};EPICERIE DU COIN;-80,00`].join("\n") + "\n");
      await useProfile(page, profile.id);
      for (const path of ["/", "/budget", "/transactions", "/analyses", "/comptes", "/objectifs", "/emprunts", "/investissements", "/importer", "/parametres"]) {
        await page.goto(path);
        await expectAppReady(page);
        const tabs = page.getByRole("tab");
        for (let i = 0; i < Math.max(1, await tabs.count()); i++) {
          if (i > 0) await tabs.nth(i).click();
          const over = () => page.locator("main").evaluate((el) => el.scrollWidth - el.clientWidth);
          await expect.poll(over, { message: `${path}, onglet ${i + 1}` }).toBe(0);
          // The open tab is in view, even the last one of a row that scrolls.
          if (i > 0) await expect(tabs.nth(i)).toBeInViewport({ ratio: 0.9 });
        }
      }
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  test("une transaction montre son montant et se modifie", async ({ page, api }) => {
    const profile = await api.createProfile("Téléphone liste E2E");
    api.profileId = profile.id;
    try {
      const account = await api.createAccount({ name: "Compte courant", bank_name: "Bank A" });
      await api.importCsv(account.id, ["Date;Libelle;Montant", `${firstOfMonth};EPICERIE DU COIN;-80,00`].join("\n") + "\n");
      await useProfile(page, profile.id);
      await page.goto("/transactions");
      await expectAppReady(page);
      await expect(page.getByText(/−80,00/)).toBeInViewport({ ratio: 1 });

      // The filters wait behind their button, which counts those in use.
      const filters = page.getByRole("button", { name: /^Filtres/ });
      await expect(page.getByText("Masquer virements")).toBeHidden();
      await filters.tap();
      await expect(page.getByText("Masquer virements")).toBeVisible();

      const edit = page.getByRole("button", { name: "Modifier la transaction" });
      await expect(edit).toHaveCSS("opacity", "1");
      await edit.tap();
      await expect(page.getByRole("dialog")).toBeVisible();
    } finally {
      await api.deleteProfile(profile.id);
    }
  });

  test("une catégorie se lit en entier et garde ses actions", async ({ page, api }) => {
    const profile = await api.createProfile("Téléphone catégories E2E");
    api.profileId = profile.id;
    try {
      await api.createAccount({ name: "Compte courant", bank_name: "Bank A" });
      await useProfile(page, profile.id);
      await page.goto("/parametres");
      await expectAppReady(page);
      await page.getByRole("tab", { name: "Catégories" }).tap();
      const name = page.getByText("Alimentation", { exact: true });
      await expect(name).toBeVisible();
      expect(await name.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      await page.getByRole("button", { name: "Actions sur Alimentation" }).tap();
      await page.getByRole("menuitem", { name: "Modifier" }).tap();
      await expect(page.getByRole("dialog")).toBeVisible();
    } finally {
      await api.deleteProfile(profile.id);
    }
  });
});
