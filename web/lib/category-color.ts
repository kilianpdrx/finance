import type { Category } from "@/lib/api/hooks";

/** Rows with no category. */
export const UNCATEGORISED_COLOR = "#94a3b8";
/** The slice that adds up what is too small to be shown apart: no category's colour. */
export const OTHERS_COLOR = "color-mix(in oklch, var(--muted-foreground) 45%, transparent)";

/** A category is drawn in its own colour everywhere — never in one that depends on
 *  its rank in a chart, which changed with the period and disagreed with the table. */
export function categoryColor(categories: Pick<Category, "id" | "color">[], id: number | null): string {
  return categories.find((c) => c.id === id)?.color ?? UNCATEGORISED_COLOR;
}
