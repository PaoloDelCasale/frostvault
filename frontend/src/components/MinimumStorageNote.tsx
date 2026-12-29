import { useMoney } from "@/money";
import { minimumParams, type MinimumStorageAmount, type MinimumTranslate } from "@/lib/minimumStorage";

/** Deleting now saves nothing, and from when it would: always visible, it is a cost (#731). */
export function MinimumStorageNote({ amount, t, locale, testId = "minimum-storage-note" }: {
  amount: MinimumStorageAmount | null | undefined;
  t: MinimumTranslate;
  locale?: string;
  testId?: string;
}) {
  const { approx } = useMoney(locale);
  if (!amount || !(amount.count > 0)) return null;
  return <p className="text-sm" role="note" data-testid={testId}>
    {t(amount.savings_from ? "minimum_storage.no_saving" : "minimum_storage.no_saving_undated", minimumParams(amount, approx, locale))}
  </p>;
}
