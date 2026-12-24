import { fireEvent, render, screen } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { CategorySelect } from "./category-select";
import type { Category } from "@/lib/api/hooks";

const categories = [
  { id: 1, name: "Maison", color: "#111111", parent_id: null, account_id: null, archived: false },
  { id: 2, name: "Loyer", color: "#222222", parent_id: 1, account_id: null, archived: false },
  { id: 3, name: "Courses", color: "#333333", parent_id: null, account_id: null, archived: false },
  { id: 4, name: "Ancienne", color: "#444444", parent_id: null, account_id: null, archived: true },
] as unknown as Category[];

describe("CategorySelect", () => {
  // jsdom lacks what Radix calls when a list opens.
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
    Element.prototype.hasPointerCapture = vi.fn(() => false);
  });

  it("closed, shows its label and builds no option", () => {
    const { container } = render(<CategorySelect value={2} onChange={() => {}} categories={categories} showNamespace />);
    expect(screen.getByRole("combobox")).toHaveTextContent("Maison ›Loyer");
    expect(screen.queryByText("Courses")).toBeNull();
    expect(container.querySelectorAll("option")).toHaveLength(0);
  });

  it("opens with the keyboard, saves the choice and closes", async () => {
    const onChange = vi.fn();
    render(<CategorySelect value={2} onChange={onChange} categories={categories} />);
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    const options = await screen.findAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Sans catégorie", "Loyer", "Courses· Global"]);
    fireEvent.keyDown(screen.getByRole("option", { name: /Courses/ }), { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith(3);
    expect(screen.queryByRole("option")).toBeNull();
  });
});
