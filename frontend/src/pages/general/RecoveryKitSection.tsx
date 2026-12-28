import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiQueryKeys, readOnMount, acknowledgeRecoveryKit, downloadRecoveryKit, fetchKeptCloudKeys, fetchRecoveryKitStatus, type RecoveryKitStatus } from "@/api";
import { MoreDetails } from "@/components/MoreDetails";
import { SettingsRow } from "@/components/SettingsRow";
import { Button } from "@/components/ui/button";
import { formatDateTime } from "@/lib/format";
import { useI18n } from "@/i18n/useI18n";
import { vaultFilesUrl } from "@/router";

export function RecoveryKitSection() {
  const { t } = useI18n();
  const [status, setStatus] = useState<RecoveryKitStatus | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Cloud-first reconnect is asynchronous; keep the durable warning's count
  // current without downloading secret material or per-file notifications.
  const loaded = useQuery({ queryKey: apiQueryKeys.recoveryKit, queryFn: fetchRecoveryKitStatus, ...readOnMount, refetchInterval: 30_000, refetchIntervalInBackground: true });
  useEffect(() => { if (loaded.data) setStatus(loaded.data); }, [loaded.data, loaded.dataUpdatedAt]);
  useEffect(() => { if (loaded.error) setError("recovery_kit.error"); }, [loaded.error, loaded.errorUpdatedAt]);
  // Kept Cloud Keys (ADR-0057, #880): what the route without a catalog finds
  // under a previous name. Read once per visit; hidden when there are none.
  const kept = useQuery({ queryKey: apiQueryKeys.keptCloudKeys, queryFn: fetchKeptCloudKeys, ...readOnMount });
  const keptVaults = (kept.data?.vaults ?? []).filter((vault) => vault.files > 0);

  async function download() {
    setBusy(true); setError("");
    try {
      const artifact = await downloadRecoveryKit();
      const url = URL.createObjectURL(artifact.blob);
      try {
        const anchor = document.createElement("a");
        anchor.href = url; anchor.download = artifact.filename;
        document.body.appendChild(anchor); anchor.click(); anchor.remove();
      } finally { URL.revokeObjectURL(url); }
      setStatus(await fetchRecoveryKitStatus());
    } catch { setError("recovery_kit.error"); }
    finally { setBusy(false); }
  }
  async function acknowledge() {
    if (!status?.fingerprint) return;
    setBusy(true); setError("");
    try { setStatus(await acknowledgeRecoveryKit(status.fingerprint)); }
    catch { setError("recovery_kit.changed"); }
    finally { setBusy(false); }
  }
  const bucket = status?.system_bucket;
  const restore = status?.metadata_restore;
  const missing = status?.awaiting_backup && bucket ? "recovery_kit.awaiting_backup" : "recovery_kit.unconfigured";
  const state = status
    ? !status.configured ? "system.state_kit_missing" : status.custody_acknowledged ? "system.state_kit_stored" : "system.state_kit_to_store"
    : loaded.error ? "system.state_unreadable" : null;
  return <>
    {/* A restore needs the Owner's action on every Vault: read without opening the row. */}
    {restore ? <div role="alert" data-testid="metadata-restore-warning" className="rounded-t-panel bg-amber-soft px-4 pt-4 pb-2 sm:px-5">
      <p>{t("recovery_kit.restore_warning", { date: formatDateTime(restore.backup_created_at) })}</p>
      <MoreDetails label={t("ui.more_details")}>{t("recovery_kit.restore_warning.details", { count: restore.updated_files })}</MoreDetails>
    </div> : null}
    <SettingsRow id="recovery-kit" title={t("recovery_kit.title")} summary={t("recovery_kit.help")}
      state={state ? t(state) : undefined} attention={state !== null && !status?.custody_acknowledged}>
      {status?.configured ? <>
        <p className="break-all text-sm">{t("recovery_kit.fingerprint")}: <code>{status.fingerprint}</code></p>
        <Button className="w-fit" disabled={busy} onClick={() => void download()}>{t("recovery_kit.download")}</Button>
        {status.custody_acknowledged
          ? <p role="status" className="text-sm">{t("recovery_kit.acknowledged")}</p>
          : <Button className="w-fit" disabled={busy} variant="secondary" onClick={() => void acknowledge()}>{t("recovery_kit.acknowledge")}</Button>}
      </> : status ? <div role="alert" data-testid={missing === "recovery_kit.awaiting_backup" ? "recovery-kit-awaiting-backup" : undefined}>
        <p>{t(missing)}</p>
        <MoreDetails label={t("ui.more_details")}>{t(`${missing}.details`, { name: bucket?.name ?? "", region: bucket?.region ?? "" })}</MoreDetails>
      </div> : null}
      {error ? <p role="alert">{t(error)}</p> : null}
      {keptVaults.length > 0 && <div className="grid gap-1 text-sm" data-testid="kept-cloud-keys">
        <p className="text-muted">{t("recovery_kit.kept_keys_intro")}</p>
        <ul className="grid gap-1">{keptVaults.map((vault) => {
          const label = t("recovery_kit.kept_keys_vault", { vault: vault.vault_name, count: vault.files });
          return <li key={vault.vault_id} className="break-words">{vault.browsable
            ? <a className="font-semibold text-ink underline" href={vaultFilesUrl(vault.vault_id, { kept_key: "1" })}>{label}</a>
            : label}</li>;
        })}</ul>
        <MoreDetails label={t("ui.more_details")}>{t("recovery_kit.kept_keys_intro.details")}</MoreDetails>
      </div>}
      {status?.configured && <MoreDetails label={t("recovery_kit.about")}>
        {t("recovery_kit.help.details").split("\n").map((line, index) => <p key={index}>{line}</p>)}
        {bucket ? <p className="break-all" data-testid="recovery-kit-system-bucket">
          {t("recovery_kit.system_bucket", { name: bucket.name, region: bucket.region })}
        </p> : null}
      </MoreDetails>}
    </SettingsRow>
  </>;
}
