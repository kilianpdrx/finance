import { describe, expect, it } from "vitest";
import { categoryColor, UNCATEGORISED_COLOR } from "./category-color";

describe("categoryColor", () => {
  const cats = [{ id: 1, color: "#3b82f6" }, { id: 2, color: "#f97316" }];
  it("gives a category its own colour, whatever its rank", () => {
    expect(categoryColor(cats, 2)).toBe("#f97316");
    expect(categoryColor([...cats].reverse(), 2)).toBe("#f97316");
  });
  it("greys out rows without a category, or whose category is not loaded yet", () => {
    expect(categoryColor(cats, null)).toBe(UNCATEGORISED_COLOR);
    expect(categoryColor([], 1)).toBe(UNCATEGORISED_COLOR);
  });
});
