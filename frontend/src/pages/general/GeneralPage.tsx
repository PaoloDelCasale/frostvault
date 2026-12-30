import type { GeneralOverview } from "@/api";
import { MoreDetails } from "@/components/MoreDetails";
import { SettingsGroup, SettingsRow } from "@/components/SettingsRow";
import { UploadRetryActions } from "@/components/UploadRetryActions";
import { useI18n } from "@/i18n";
import { RecoveryKitSection } from "./RecoveryKitSection";
import { MetadataBackupsSection } from "./MetadataBackupsSection";
import { SourceVolumesSection } from "./SourceVolumesSection";
import { DisplayCurrencySection } from "./DisplayCurrencySection";
import { BillingExportSection } from "./BillingExportSection";
import { VersionSection } from "./VersionSection";

/** Installation-wide settings only: per-Vault lists and actions live in Overview and Vault settings. */
export function GeneralPage({ overview }: { overview?: GeneralOverview }) {
  const { t } = useI18n();
  const root = overview?.dac_override ? "system.runs_as_root_dac" : "system.runs_as_root";
  const email = overview?.email_configured;
  return <div className="grid min-w-0 gap-8">
    <div>
      <h1 className="text-2xl font-bold">{t("nav.system")}</h1>
      <p className="text-sm text-muted">{t("system.subtitle")}</p>
    </div>
    {overview?.runs_as_root
      ? <div role="status" data-testid="runs-as-root" className="rounded-card border border-[var(--health-warn-border)] bg-amber-soft px-4 pt-4 pb-2">
        <p>{t(root)}</p>
        <MoreDetails label={t("ui.more_details")}>{t(`${root}.details`)}</MoreDetails>
      </div>
      : null}
    <SettingsGroup id="recovery" title={t("system.group_recovery")}>
      <RecoveryKitSection />
      <MetadataBackupsSection />
    </SettingsGroup>
    <SettingsGroup id="server" title={t("system.group_server")}>
      <SourceVolumesSection />
      <SettingsRow id="failed-uploads" title={t("system.uploads_title")} summary={t("system.uploads_summary")} more={t("uploads.retry_help.details")}>
        <UploadRetryActions />
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="notices" title={t("system.group_notices")}>
      <SettingsRow id="email" title={t("system.email_title")} summary={t("system.email_summary")} attention={email === false}
        state={email === undefined ? undefined : t(email ? "system.state_email_on" : "system.state_email_off")}>
        {email === undefined ? null
          : <p role="status" className="text-sm" data-testid={email ? undefined : "email-not-configured"}>{t(email ? "system.email_on" : "system.email_off")}</p>}
        <MoreDetails label={t("system.email_how")}>{t("system.email_how.details")}</MoreDetails>
      </SettingsRow>
      <DisplayCurrencySection />
      <BillingExportSection />
    </SettingsGroup>
    <SettingsGroup id="about" title={t("system.group_about")}>
      <VersionSection />
    </SettingsGroup>
  </div>;
}
