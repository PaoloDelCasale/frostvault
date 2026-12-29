import { useQuery } from "@tanstack/react-query";
import { apiQueryKeys, fetchBillingExport, type BillingExportStatus } from "@/api";
import { BilledCategoryList, BilledDataDate, BilledStale, BillingExportState, BillingSetupSteps, exactCharges } from "@/components/BilledCost";
import { MoreDetails } from "@/components/MoreDetails";
import { SettingsRow } from "@/components/SettingsRow";
import { useI18n } from "@/i18n";
import type { I18nContextValue } from "@/i18n/context";
import { errorMessage } from "@/lib/errorMessage";
import { formatMonth } from "@/lib/format";
import { useMoney, type Money } from "@/money";
import { vaultSettingsUrl } from "@/router";

type Period = BillingExportStatus["periods"][number];

function PeriodTable({ period, currency }: { period: Period; currency: string | null }) {
  const { t, locale } = useI18n();
  const { money } = useMoney(locale);
  const rows = [
    ...period.vaults.map((vault) => ({ key: `vault-${vault.vault_id}`, label: <a href={vaultSettingsUrl(vault.vault_id, "usage")} className="font-semibold text-ink underline">{vault.name ?? vault.bucket}</a>, entry: vault })),
    ...period.installation.map((entry) => ({ key: `${entry.role}-${entry.bucket}`, label: <span>{t(`billed_cost.role_${entry.role}`, { bucket: entry.bucket })}</span>, entry })),
  ];
  return <div className="grid gap-2" data-testid={`billing-period-${period.period}`}>
    <h4 className="flex flex-wrap justify-between gap-2 font-semibold"><span>{formatMonth(period.period, locale)}</span>
      <span className="tabular-nums">{t("billed_cost.period_total", { cost: money(period.total, { currency }) })}</span></h4>
    {rows.length === 0 ? <p className="text-sm text-muted">{t("billed_cost.no_charges")}</p>
      : <ul className="grid">{rows.map((row) => <li key={row.key} className="grid gap-1 border-t border-line py-2" data-testid="billing-row">
        <span className="flex flex-wrap justify-between gap-2 text-sm"><span className="min-w-0 break-words">{row.label}</span>
          <span className="font-semibold tabular-nums">{money(row.entry.total, { currency })}</span></span>
        <details className="text-sm"><summary className="w-fit cursor-pointer text-muted">{t("billed_cost.categories_show")}</summary>
          <BilledCategoryList categories={row.entry.categories} currency={currency} /></details>
      </li>)}</ul>}
  </div>;
}

/** The row's state: the newest month's bill, or why there is none yet. */
function billingState(data: BillingExportStatus, t: I18nContextValue["t"], money: Money["money"], locale: string): string {
  if (data.state !== "ok") return t(`system.state_bill_${data.state}`);
  if (data.stale) return t("system.state_bill_stale");
  const newest = data.periods[0];
  return newest ? t("system.state_bill_month", { cost: money(newest.total, { currency: data.currency }), month: formatMonth(newest.period, locale) })
    : t("system.state_bill_waiting");
}

/**
 * The billing export on the System page (#738): its state, every bucket's
 * Billed Cost once read (Vault Buckets by Vault, the System Bucket and a
 * shared bucket as installation rows) and the one-time setup steps. A Vault
 * page links here with #billing-export.
 */
export function BillingExportSection() {
  const { t, locale } = useI18n();
  const { money, changes } = useMoney(locale);
  const query = useQuery({ queryKey: apiQueryKeys.billingExport, queryFn: fetchBillingExport, retry: false });
  const data = query.data;
  // «How to set up the billing export» on a Vault page links here: show the steps at once.
  const linked = window.location.hash === "#billing-export";
  return <SettingsRow id="billing-export" title={t("billed_cost.system_title")} summary={t("billed_cost.system_summary")}
    state={query.error ? t("system.state_unreadable") : data && billingState(data, t, money, locale)}
    attention={Boolean(query.error) || data?.state === "error" || (data?.state === "ok" && data.stale)}
    more={t("billed_cost.system_summary.details")}>
    <div className="grid min-w-0 gap-4" data-testid="billing-export">
      {query.error ? <p role="alert" className="text-sm text-destructive">{errorMessage(query.error, t)}</p>
        : !data ? <p role="status" className="text-sm text-muted">{t("ui.loading")}</p>
          : <>
            <BillingExportState status={data} />
            {data.state === "ok" && <>
              <BilledStale status={data} />
              {data.periods.map((period) => <PeriodTable key={period.period} period={period} currency={data.currency} />)}
              <BilledDataDate status={data} />
              <p className="text-xs text-muted">{t("billed_cost.not_estimate")}</p>
              {changes(data.currency) && data.periods.length > 0 && <MoreDetails label={t("billed_cost.exact_show")} className="text-xs">{exactCharges(data.periods, data.currency, t, locale).join("\n")}</MoreDetails>}
            </>}
            <details className="rounded-card border border-line" open={linked && data.state !== "ok" && data.state !== "unavailable"}>
              <summary className="min-h-11 cursor-pointer px-3 py-3 font-semibold">{t("billed_cost.setup_title")}</summary>
              <div className="border-t border-line p-3"><BillingSetupSteps bucket={data.bucket} prefix={data.prefix} /></div>
            </details>
          </>}
    </div>
  </SettingsRow>;
}
