import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { readOnMount, apiQueryKeys, fetchGeneralVaults, vaultApi, type LifecycleResponse, type OperationPolicy } from "@/api";
import { VaultPauseControl } from "@/components/VaultPauseControl";
import { StopProtectionDialog } from "@/components/StopProtectionDialog";
import { notify } from "@/components/toastQueue";
import { SavedIndicator } from "@/components/SavedIndicator";
import { SettingsGroup, SettingsRow } from "@/components/SettingsRow";
import { useSavedFlash } from "@/components/useSavedFlash";
import { Button } from "@/components/ui/button";
import { UploadRetryActions } from "@/components/UploadRetryActions";
import { useI18n } from "@/i18n";
import { formatBytes } from "@/lib/format";
import { useMoney } from "@/money";
import { ReconnectVaultDialog } from "@/pages/general/ReconnectVaultDialog";
import { CleanupPanel } from "./CleanupPanel";
import { CloudUsagePanel } from "./CloudUsagePanel";
import { ExclusionsPanel } from "./ExclusionsPanel";
import { LifecyclePanel } from "./LifecyclePanel";
import { MinimumStoragePanel } from "./MinimumStoragePanel";
import { RetentionPanel } from "./RetentionPanel";
import { RetentionLockPanel } from "./RetentionLockPanel";
import { UploadVerificationPanel } from "./UploadVerificationPanel";
import { readCleanup, type CleanupKind, type CleanupState } from "./cleanupApi";
import { planName } from "./storagePlan";
import { errorMessage } from "@/lib/errorMessage";

type Notice = (message: string, error?: boolean) => void;

/** What a row shows: the last answer read, or what its panel has stored since. */
function useStored<T>(read: { data: T | undefined }): [T | null, (next: T) => void] {
  const [stored, setStored] = useState<T | null>(null);
  useEffect(() => { setStored(read.data ?? null); }, [read.data]);
  return [stored, setStored];
}

/** The state of a row whose value could not be read; the reason is inside it. */
function useRowState() {
  const { t } = useI18n();
  return (failed: boolean, value: string | null, attention = false) => failed
    ? { state: t("settings.state_unavailable"), attention: true }
    : { state: value ?? "…", attention };
}

function CleanupRow({ kind, vaultId, paused, onNotice }: { kind: CleanupKind; vaultId: number; paused?: boolean; onNotice: Notice }) {
  const { t } = useI18n();
  const rowState = useRowState();
  const read = useQuery(readCleanup(kind, vaultId));
  const [stored, setStored] = useStored<CleanupState>(read);
  return <SettingsRow id={kind === "duplicate" ? "duplicates" : "mirror"} title={t(`${kind}_cleanup.title`)}
    {...rowState(read.isError, stored && (stored.enabled ? t("settings.state_days", { count: stored.grace_days }) : t("settings.state_off")))}
    summary={t(`${kind}_cleanup.summary`)} more={t(`${kind}_cleanup.summary.details`)}>
    <CleanupPanel kind={kind} vaultId={vaultId} paused={paused} onNotice={onNotice} onStored={setStored} />
  </SettingsRow>;
}

function PlanRow({ vaultId, onNotice }: { vaultId: number; onNotice: Notice }) {
  const { t, ready } = useI18n();
  const rowState = useRowState();
  const read = useQuery({ queryKey: apiQueryKeys.lifecycle(vaultId), queryFn: () => vaultApi(vaultId).lifecycle(), enabled: ready, ...readOnMount });
  const [stored, setStored] = useStored<LifecycleResponse>(read);
  return <SettingsRow id="plan" title={t("folder_settings.plan_title")} {...rowState(read.isError, stored?.profile ? t(`folder_settings.plan_${planName(stored)}`) : null)}
    summary={t("folder_settings.plan_help")}>
    <LifecyclePanel vaultId={vaultId} onNotice={onNotice} onStored={setStored} />
  </SettingsRow>;
}

function UsageRow({ vaultId }: { vaultId: number }) {
  const { t, locale } = useI18n();
  const { approx } = useMoney(locale);
  const rowState = useRowState();
  const read = useQuery({ queryKey: apiQueryKeys.cloudUsage(vaultId), queryFn: () => vaultApi(vaultId).cloudUsage(), retry: false });
  const estimate = read.data?.estimate;
  return <SettingsRow id="usage" title={t("cloud_usage.title")} summary={t("cloud_usage.summary")}
    {...rowState(read.isError, !estimate ? null : estimate.versions === 0 ? t("settings.state_empty") : t("settings.state_usage", {
      size: formatBytes(estimate.bytes, locale), cost: approx(estimate.monthly_cost, { currency: estimate.currency }),
    }))}>
    <CloudUsagePanel vaultId={vaultId} />
  </SettingsRow>;
}

export function VaultSettingsPanel({ vaultId, vaultName, onStopped }: { vaultId: number; vaultName: string; onStopped: () => void }) {
  const { t } = useI18n();
  const rowState = useRowState();
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [stop, setStop] = useState(false);
  const [reconnect, setReconnect] = useState(false);
  const [autoSaved, flashAutoSaved] = useSavedFlash();
  const show = useCallback((message: string, error = false) => notify(message, error ? "error" : "success"), []);
  const vaults = useQuery({ queryKey: apiQueryKeys.generalVaults, queryFn: fetchGeneralVaults, retry: false });
  const vault = vaults.data?.items.find((item) => item.id === vaultId) ?? null;
  const stopped = vault?.lifecycle === "stopping" || vault?.lifecycle === "tombstone";
  // One read of the policy serves this toggle, the rows and their panels.
  const read = useQuery({ queryKey: apiQueryKeys.operationPolicy(vaultId), queryFn: () => vaultApi(vaultId).policy(), ...readOnMount });
  const [policy, setPolicy] = useStored<OperationPolicy>(read);
  const loadError = read.error ? errorMessage(read.error, t) : "";
  const auto = policy?.auto_upload ?? null;
  const rules = (policy?.exclude_globs?.length ?? 0) + (policy?.include_globs?.length ?? 0);
  async function toggle() {
    if (auto === null) return;
    setBusy(true);
    try {
      // A checkbox saves on change and confirms beside itself, not with a toast (#658).
      setPolicy(await vaultApi(vaultId).updatePolicy({ auto_upload: !auto })); flashAutoSaved();
    } catch (error) { show(errorMessage(error, t), true); }
    finally { setBusy(false); }
  }
  return <div className="grid min-w-0 gap-6" data-testid="vault-settings">
    <SettingsGroup id="protection" title={t("settings.group_protection")}>
      <SettingsRow id="protection" title={t("settings.auto_title")} {...rowState(read.isError, auto === null ? null : t(auto ? "settings.state_on" : "settings.state_off"), auto === false)}
        summary={t("settings.auto_summary")} more={`${t("settings.auto_summary.details")}\n${t("uploads.retry_help.details")}`}>
        {loadError && <p role="alert" className="text-sm text-destructive">{loadError}</p>}
        <div className="grid gap-1">
          <div className="flex flex-wrap items-center gap-x-3">
            <label className="flex min-h-11 items-center gap-3 font-semibold"><input type="checkbox" className="size-5 accent-[var(--green)]" checked={auto ?? false} disabled={auto === null || busy} onChange={() => void toggle()} />{t("folder_settings.policy_auto_upload")}</label>
            <SavedIndicator visible={autoSaved} />
          </div>
          {auto === false && <p className="text-sm text-muted" data-testid="auto-upload-off-hint">{t("settings.auto_off")}</p>}
        </div>
        <UploadRetryActions vaultId={vaultId} showHelp={false} />
      </SettingsRow>
      {!stopped && <SettingsRow id="pause" title={t("vault_pause.title")} {...rowState(vaults.isError, vault && t(vault.paused ? "settings.state_paused" : "settings.state_not_paused"), vault?.paused)}
        summary={t("vault_pause.help")} more={t("vault_pause.help.details")}>
        <VaultPauseControl key={vaultId} vaultId={vaultId} paused={vault?.paused} />
      </SettingsRow>}
      <SettingsRow id="exclusions" title={t("exclusions.title")} {...rowState(read.isError, policy && t(rules === 0 ? "settings.state_no_rules" : "settings.state_rules", { count: rules }))}
        summary={t("exclusions.summary")} more={t("exclusions.summary.details")}>
        <ExclusionsPanel vaultId={vaultId} onNotice={show} onStored={setPolicy} />
      </SettingsRow>
      <SettingsRow id="verification" title={t("verification.title")} {...rowState(read.isError, policy && (policy.effective_upload_verification ? t(`settings.state_verification.${policy.effective_upload_verification}`) : "—"))}
        summary={t("settings.verification_summary")} more={t("settings.verification_summary.details")}>
        <UploadVerificationPanel vaultId={vaultId} onNotice={show} onStored={setPolicy} />
      </SettingsRow>
      {vault?.retention_lock_days ? <SettingsRow id="retention-lock" title={t("retention_lock.title")} state={t("settings.state_lock", { count: vault.retention_lock_days })}
        summary={t("retention_lock.summary")} more={t("retention_lock.summary.details")}>
        <RetentionLockPanel vaultId={vaultId} />
      </SettingsRow> : null}
    </SettingsGroup>
    <SettingsGroup id="space" title={t("settings.group_space")}>
      <SettingsRow id="local" title={t("settings.local_title")} {...rowState(read.isError, policy && (policy.local_release_after_days
        ? t("settings.state_after", { period: t(`folder_settings.retention_period_${policy.local_release_after_days}`) }) : t("settings.state_off")))}
        summary={t("settings.local_summary")} more={t("settings.local_summary.details")}>
        <RetentionPanel vaultId={vaultId} onNotice={show} onStored={setPolicy} />
      </SettingsRow>
      {!stopped && <CleanupRow kind="duplicate" vaultId={vaultId} paused={vault?.paused} onNotice={show} />}
      {!stopped && <CleanupRow kind="mirror" vaultId={vaultId} paused={vault?.paused} onNotice={show} />}
    </SettingsGroup>
    <SettingsGroup id="cloud" title={t("settings.group_cloud")}>
      <PlanRow vaultId={vaultId} onNotice={show} />
      <UsageRow vaultId={vaultId} />
      {/* Read only once opened: the summary reads every version of the Vault (#731). */}
      <SettingsRow id="minimum" lazy title={t("minimum_storage.title")} summary={t("minimum_storage.summary")} more={t("minimum_storage.summary.details")}>
        <MinimumStoragePanel vaultId={vaultId} />
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="danger" danger title={t("settings.danger_title")}>
      {vault && !stopped && <SettingsRow id="reconnect" title={t("settings.folder_title")}
        {...(vault.lifecycle === "reconnect_required" ? { state: t("settings.state_reconnect"), attention: true } : {})}
        summary={t(vault.lifecycle === "active" ? "general.reconnect_active_hint" : "general.reconnect_help")} more={t("general.reconnect_active_hint.details")}>
        <p className="break-all text-sm">{t(vault.lifecycle === "reconnect_required" ? "general.reconnect_old_root" : "general.reconnect_current_root")}: {vault.source_root}</p>
        <Button className="w-fit" variant="secondary" onClick={() => setReconnect(true)}>{t("general.reconnect_vault")}</Button>
      </SettingsRow>}
      <SettingsRow id="stop" title={t("settings.stop_title")} {...(stopped ? { state: t("settings.state_stopped"), attention: true } : {})} summary={t("stop_protection.local_retained")}>
        <Button className="w-fit" variant={stopped ? "secondary" : "danger"} onClick={() => setStop(true)}>{t(stopped ? "stop_protection.status" : "stop_protection.title")}</Button>
      </SettingsRow>
    </SettingsGroup>
    <ReconnectVaultDialog open={reconnect} onOpenChange={setReconnect} vault={vault} onNotice={show}
      onCompleted={async () => { await client.invalidateQueries({ queryKey: apiQueryKeys.generalVaults }); }} />
    <StopProtectionDialog open={stop} onOpenChange={setStop} vaultId={vaultId} vaultName={vaultName} onCompleted={onStopped} />
  </div>;
}
