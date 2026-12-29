import { createContext, useContext, useMemo } from "react";

import type { DisplayCurrencyStatus } from "@/api";
import { formatDate, formatMoney, sumOfCents, type MoneyOptions } from "@/lib/format";

/** What AWS prices and bills in; every Cost Estimate of the API is in it, before tax. */
export const LIST_PRICE_CURRENCY = "USD";

/** The Display Currency of the installation (#916, ADR-0059). */
export type MoneySetting = Pick<DisplayCurrencyStatus, "currency" | "vat_percent" | "state" | "rates" | "rates_date">;

/** Amounts exactly as AWS lists them: the setting until the Owner changes it. */
export const LIST_PRICES: MoneySetting = { currency: LIST_PRICE_CURRENCY, vat_percent: 0, state: "not_needed", rates: {}, rates_date: null };

/** `null` while the setting is being read: amounts read «—», never in the wrong currency. */
export const MoneyContext = createContext<MoneySetting | null>(LIST_PRICES);

type Translate = (key: string, params?: Record<string, string | number>) => string;
type Amount = number | string | null | undefined;
type Options = Pick<MoneyOptions, "signed"> & { currency?: string | null };

/** Units of the Display Currency per unit of `source`; null without a rate. */
function rateFor(setting: MoneySetting, source: string): number | null {
  if (source === setting.currency) return 1;
  const have = setting.rates[source];
  const want = setting.rates[setting.currency];
  return have > 0 && want > 0 ? want / have : null;
}

/** The setting in one or two sentences, for the details beside an amount. */
export function moneyNote(setting: MoneySetting | null, t: Translate, locale?: string): string {
  if (!setting) return "";
  const converted = setting.currency !== LIST_PRICE_CURRENCY && rateFor(setting, LIST_PRICE_CURRENCY) !== null;
  const vat = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(setting.vat_percent);
  return [
    converted ? t("money.converted", { date: formatDate(setting.rates_date, locale) }) : t(setting.state === "missing" ? "money.no_rate" : "money.dollars"),
    t(setting.vat_percent > 0 ? "money.vat" : "money.no_vat", { vat }),
  ].join(" ");
}

/**
 * Amounts as the Owner reads them. The API keeps AWS's own amounts (`currency`,
 * US dollars unless said); they are converted, with VAT, only here. An amount
 * without a rate stays in its own currency and is labelled with it.
 */
export function useMoney(locale?: string) {
  const setting = useContext(MoneyContext);
  return useMemo(() => {
    const convert = (value: Amount, source: string) => {
      if (!setting || value === null || value === undefined || value === "") return { value: null, currency: source };
      const rate = rateFor(setting, source);
      return { value: Number(value) * (rate ?? 1) * (1 + setting.vat_percent / 100), currency: rate === null ? source : setting.currency };
    };
    const money = (value: Amount, { currency, signed }: Options = {}) => {
      const shown = convert(value, currency ?? LIST_PRICE_CURRENCY);
      return formatMoney(shown.value, { currency: shown.currency, locale, signed });
    };
    return {
      money,
      /** An estimate: «~3,42 €»; an amount under a cent keeps only its «<» (#731). */
      approx: (value: Amount, options?: Options) => {
        const text = money(value, options);
        return text === "—" || text.startsWith("<") ? text : `~${text}`;
      },
      /** The sum of amounts as they read, each rounded to the cent: it always matches its rows. */
      total: (values: number[], currency?: string | null) => {
        const shown = values.map((value) => convert(value, currency ?? LIST_PRICE_CURRENCY));
        return formatMoney(setting ? sumOfCents(shown.map((amount) => amount.value ?? 0)) : null,
          { currency: shown[0]?.currency ?? convert(0, currency ?? LIST_PRICE_CURRENCY).currency, locale });
      },
      /** Whether an amount in `currency` reads differently from the original. */
      changes: (currency?: string | null) => {
        const source = currency ?? LIST_PRICE_CURRENCY;
        return setting !== null && (setting.vat_percent > 0 || convert(1, source).currency !== source);
      },
      note: (t: Translate) => moneyNote(setting, t, locale),
    };
  }, [setting, locale]);
}

export type Money = ReturnType<typeof useMoney>;
