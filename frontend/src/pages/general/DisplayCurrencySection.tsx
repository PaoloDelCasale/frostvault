import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { apiQueryKeys, fetchDisplayCurrency, updateDisplayCurrency, type DisplayCurrencyStatus } from "@/api";
import { FormField, FormInput } from "@/components/FormField";
import { MenuSelect } from "@/components/MenuSelect";
import { SavedIndicator } from "@/components/SavedIndicator";
import { SettingsRow } from "@/components/SettingsRow";
import { useSavedFlash } from "@/components/useSavedFlash";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n";
import { errorMessage } from "@/lib/errorMessage";
import { formatDate } from "@/lib/format";
import { LIST_PRICE_CURRENCY, moneyNote } from "@/money";

/** The currency's name in the page language: «euro», «US dollar». */
function currencyName(code: string, locale: string): string {
  const name = new Intl.DisplayNames(locale, { type: "currency" }).of(code) ?? code;
  return name.charAt(0).toLocaleUpperCase(locale) + name.slice(1);
}

function CurrencyForm({ data }: { data: DisplayCurrencyStatus }) {
  const { t, locale } = useI18n();
  const client = useQueryClient();
  const [currency, setCurrency] = useState(data.currency);
  const [vat, setVat] = useState(String(data.vat_percent));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, flashSaved] = useSavedFlash();
  const options = useMemo(() => data.currencies
    .map((code) => ({ value: code, label: `${currencyName(code, locale)} (${code})` }))
    .sort((a, b) => a.label.localeCompare(b.label, locale)), [data.currencies, locale]);
  const percent = Number(vat);
  const valid = vat.trim() !== "" && percent >= 0 && percent <= 100 && Number(percent.toFixed(2)) === percent;
  const dirty = currency !== data.currency || percent !== data.vat_percent || !valid;
  async function save() {
    setBusy(true);
    setError("");
    try {
      const next = await updateDisplayCurrency({ currency, vat_percent: percent });
      // Every amount on screen follows at once.
      client.setQueryData(apiQueryKeys.displayCurrency, next);
      flashSaved();
    } catch (cause) {
      setError(errorMessage(cause, t));
    } finally {
      setBusy(false);
    }
  }
  return <form className="grid gap-3" onSubmit={(event) => { event.preventDefault(); if (dirty && valid && !busy) void save(); }}>
    <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_8rem]">
      <FormField label={t("money.currency")} htmlFor="display-currency" labelAsText>
        <MenuSelect id="display-currency" label={t("money.currency")} value={currency} options={options} disabled={busy} onValueChange={(value) => setCurrency(value as DisplayCurrencyStatus["currency"])} />
      </FormField>
      <FormField label={t("money.vat_label")} htmlFor="display-vat">
        <FormInput id="display-vat" type="number" inputMode="decimal" min="0" max="100" step="0.01" value={vat} disabled={busy} aria-invalid={!valid} onChange={(event) => setVat(event.target.value)} />
      </FormField>
    </div>
    <div className="flex flex-wrap items-center gap-3">
      <Button type="submit" variant={dirty ? "primary" : "secondary"} disabled={busy || !dirty || !valid} className="w-fit">{t("money.save")}</Button>
      <SavedIndicator visible={saved} />
    </div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </form>;
}

/** «Currency and VAT» on the System page (#916): how every amount is shown and sent. */
export function DisplayCurrencySection() {
  const { t, locale } = useI18n();
  const query = useQuery({ queryKey: apiQueryKeys.displayCurrency, queryFn: fetchDisplayCurrency });
  const data = query.data;
  const troubled = data?.state === "missing" || data?.state === "stale";
  const vat = data && data.vat_percent > 0
    ? t("money.state_vat", { vat: new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(data.vat_percent) }) : t("money.state_no_vat");
  return <SettingsRow id="display-currency-setting" title={t("money.title")} summary={t("money.summary")}
    state={query.error ? t("system.state_unreadable") : data && (troubled ? t(`money.state_${data.state}`) : `${currencyName(data.currency, locale)} · ${vat}`)}
    attention={Boolean(query.error) || troubled} more={t("money.summary.details")}>
    {query.error ? <p role="alert" className="text-sm text-destructive">{errorMessage(query.error, t)}</p>
      : !data ? <p role="status" className="text-sm text-muted">{t("ui.loading")}</p> : <>
        <CurrencyForm data={data} />
        <p className={troubled ? "text-sm font-semibold" : "text-sm text-muted"} role="status" data-testid="display-currency-note">
          {data.state === "stale" ? t("money.stale", { date: formatDate(data.rates_date, locale) }) : moneyNote(data, t, locale)}
          {data.currency !== LIST_PRICE_CURRENCY && data.state === "missing" ? ` ${t("money.retry")}` : ""}
        </p>
      </>}
  </SettingsRow>;
}
