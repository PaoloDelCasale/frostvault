import type { Money } from "@/money";
import { formatBytes, formatGroupedCount, formatUtcDate } from "@/lib/format";

export type MinimumTranslate = (key: string, params?: Record<string, string | number>) => string;

export type MinimumStorageAmount = {
  count: number;
  bytes: number;
  remaining_cost: number;
  savings_from?: string | null;
  estimated_count?: number;
  currency?: string;
  by_storage_class: { storage_class: string; minimum_days: number }[];
};

type Kind = "files" | "versions";

export function minimumParams(amount: MinimumStorageAmount, approx: Money["approx"], locale?: string) {
  return {
    count: amount.count,
    count_shown: formatGroupedCount(amount.count, locale),
    bytes: formatBytes(amount.bytes, locale),
    cost: approx(amount.remaining_cost, { currency: amount.currency }),
    // In UTC, like the month-by-month release of the Vault summary.
    date: formatUtcDate(amount.savings_from, locale),
  };
}

/**
 * The paragraphs behind the note, for its «More details»: how many files (or
 * copies) are within their Minimum Storage Duration, and what is estimated.
 */
export function minimumStorageDetails(amount: MinimumStorageAmount | null | undefined, t: MinimumTranslate, kind: Kind, approx: Money["approx"], locale?: string): string[] {
  if (!amount || !(amount.count > 0)) return [];
  const classes = amount.by_storage_class.filter((entry) => entry.minimum_days > 0);
  const params = minimumParams(amount, approx, locale);
  const lead = classes.length === 1
    ? t(`minimum_storage.${kind}_in_class`, { ...params, class: t(`storage.${classes[0].storage_class}`), days: classes[0].minimum_days })
    : t(`minimum_storage.${kind}_mixed`, params);
  const estimated = amount.estimated_count ?? 0;
  return [lead,
    estimated > 0 ? t(kind === "versions" ? "minimum_storage.estimated_entry_versions" : "minimum_storage.estimated_entry",
      { count: estimated, count_shown: formatGroupedCount(estimated, locale) }) : "",
    t("minimum_storage.list_price")].filter(Boolean);
}
