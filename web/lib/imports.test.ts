import { describe, expect, it } from "vitest";
import { undoImportMessage, utc } from "./imports";

describe("utc", () => {
  it("reads the API's bare timestamp as UTC", () => {
    expect(utc("2026-12-03T17:48:00").toISOString()).toBe("2026-12-03T17:48:00.000Z");
    expect(utc("2026-12-03T17:48:00Z").toISOString()).toBe("2026-12-03T17:48:00.000Z");
    expect(utc("2026-12-03T18:48:00+01:00").toISOString()).toBe("2026-12-03T17:48:00.000Z");
  });
});

describe("undoImportMessage", () => {
  it("says what goes, from which account, and that the file can come back", () => {
    expect(undoImportMessage({ transactions: 39, filename: "UBS.csv", account_name: "Eurocompte", edited: 0 }))
      .toBe("39 transactions de UBS.csv seront retirées de Eurocompte. Vous pourrez réimporter le fichier.");
  });

  it("warns that changes made by hand since go too", () => {
    expect(undoImportMessage({ transactions: 3, filename: "bleu.csv", account_name: "Eurocompte", edited: 1 }))
      .toBe("3 transactions de bleu.csv seront retirées de Eurocompte. Dont 1 modifiée à la main depuis l'import : ce changement sera perdu. Vous pourrez réimporter le fichier.");
    expect(undoImportMessage({ transactions: 1, account_name: "UBS" }))
      .toBe("1 transaction sera retirée de UBS. Vous pourrez réimporter le fichier.");
  });
});
