
import { useQuery } from "@tanstack/react-query";
import { apiQueryKeys, readOnMount, fetchGeneralSourceVolumes } from "@/api";
import { MoreDetails } from "@/components/MoreDetails";
import { SettingsRow } from "@/components/SettingsRow";
import { useI18n } from "@/i18n/useI18n";
import { errorMessage } from "@/lib/errorMessage";
import { detailsOf } from "@/lib/textDetails";
import { cn } from "@/lib/utils";

type HealthTone = "good" | "warn" | "bad";
/** Volume health is coloured by state (#658): healthy green, needs a look amber, unusable red. */
function sourceHealthTone(health: string): HealthTone {
  if (health === "ok") return "good";
  if (health === "read_only" || health === "scan_required") return "warn";
  return "bad";
}
const HEALTH_TONE_CLASSES: Record<HealthTone, string> = {
  good: "bg-[var(--state-both-bg)] text-[var(--state-both-fg)]",
  warn: "bg-[var(--state-pending-bg)] text-[var(--state-pending-fg)]",
  bad: "bg-[var(--state-problem-bg)] text-[var(--state-problem-fg)]",
};

export function SourceVolumesSection() {
  const { t } = useI18n();
  const loaded = useQuery({ queryKey: apiQueryKeys.sourceVolumes, queryFn: fetchGeneralSourceVolumes, ...readOnMount });
  const items = loaded.data?.items;
  const error = loaded.error ? errorMessage(loaded.error, t) : "";

  const unhealthy = items?.filter((item) => sourceHealthTone(item.health) !== "good").length ?? 0;
  const state = error ? t("system.state_unreadable") : !items ? undefined
    : unhealthy ? t("system.state_volumes_check", { count: unhealthy })
      : items.length ? t("system.state_volumes_ok", { count: items.length }) : t("system.state_volumes_none");

  return <SettingsRow id="source-volumes" title={t("general.sources_heading")} summary={t("general.sources_subtitle")}
    state={state} attention={Boolean(error) || unhealthy > 0}>
    {error ? <p role="alert">{error}</p>
      : !items ? <p className="text-sm text-muted">{t("general.sources_loading")}</p>
        : items.length === 0 ? <>
          <p className="text-sm">{t("general.sources_empty")} {t("general.sources_nested_mount_help")}</p>
          <MoreDetails label={t("ui.more_details")}>{t("general.sources_nested_mount_help.details")}</MoreDetails>
        </> : <ul className="grid gap-3" role="list">
          {items.map((item) => {
            const diagnostic = `general.sources_diagnostic_${item.health}`;
            const more = item.diagnostic ? "" : detailsOf(t, diagnostic);
            return <li key={item.alias} className="grid min-w-0 gap-2 rounded-card border border-line p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <h4 className="min-w-0 break-all font-semibold">{item.path}</h4>
                <span data-testid="source-health" data-tone={sourceHealthTone(item.health)}
                  className={cn("rounded-[10px] px-3 py-1 text-xs font-bold uppercase", HEALTH_TONE_CLASSES[sourceHealthTone(item.health)])}>
                  {t(`general.sources_health_${item.health}`)}
                </span>
              </div>
              <p className="text-sm text-muted">{t(`general.sources_access_${item.access}`)} · {t("general.sources_vault_count", { count: item.vault_count })}</p>
              {item.diagnostic || item.health !== "ok" ? <p className="text-sm" role="status">{item.diagnostic || t(diagnostic)}</p> : null}
              {more ? <MoreDetails label={t("ui.more_details")}>{more}</MoreDetails> : null}
            </li>;
          })}
        </ul>}
  </SettingsRow>;
}
