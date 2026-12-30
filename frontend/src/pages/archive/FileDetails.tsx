import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiQueryKeys, vaultApi, type CloudDeletionPreview, type CloudDeletionSettings, type FileVersionsResponse } from "@/api";
import { Sheet } from "@/components/Sheet";
import { Badge } from "@/components/Badge";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { MoreDetails } from "@/components/MoreDetails";
import { Button } from "@/components/ui/button";
import { StorageBadge } from "@/components/StorageBadge";
import { CloudPurgeDialog } from "./CloudPurgeDialog";
import { VerificationEvidence } from "./VerificationEvidence";
import { itemStateBadge } from "./protectionLabel";
import { formatBytes, formatDateTime, formatUtcDate, recoveryTimeKey } from "@/lib/format";
import { recoveryTimeline } from "./recoveryLabel";
import type { Target } from "./RecoverSelection";
import { errorMessage } from "@/lib/errorMessage";
import { detailsOf, jobDetails } from "@/lib/textDetails";
import { vaultSettingsUrl } from "@/router";

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div className="grid min-w-0 gap-0.5"><dt className="text-xs text-muted">{label}</dt><dd className="min-w-0 font-medium">{children}</dd></div>;
}

const INTEGRITY = new Set(["verified", "unverified", "mismatch"]);
function integrity(value: unknown, t: (key: string) => string) {
  return typeof value === "string" && INTEGRITY.has(value) ? t(`integrity.${value}`) : typeof value === "string" ? value : "—";
}

export function FileDetails({ target, t, onClose, onRecover, onRefresh }: { target: Target; t: (key: string, params?: Record<string, string | number>) => string; onClose: () => void; onRecover: () => void; onRefresh: () => void }) {
  const api = vaultApi(target.vaultId);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [replace, setReplace] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [beforeId, setBeforeId] = useState<number>();
  const [jobId, setJobId] = useState<number>();
  const history = useQuery({ queryKey: apiQueryKeys.fileJobHistory(target.vaultId, target.item.path, beforeId, revision), enabled: historyOpen, queryFn: () => api.fileJobs(target.item.path, beforeId) });
  const linkedJob = useQuery({ queryKey: apiQueryKeys.linkedJob(target.vaultId, jobId, revision), enabled: jobId !== undefined, queryFn: () => api.job(jobId!) });
  const [deletion, setDeletion] = useState<{ settings: CloudDeletionSettings; preview: CloudDeletionPreview } | null>(null);
  const data = useQuery({ queryKey: apiQueryKeys.fileSheet(target.vaultId, target.item.path, revision), queryFn: async () => {
    const [item, versions, jobs] = await Promise.all([api.details(target.item.path), api.versions(target.item.path), api.jobs({ actions: ["cloud-purge"], activeOnly: true, path: target.item.path })]);
    return { item, versions, jobs };
  } });
  const item = data.data?.item.type === "file" ? data.data.item : undefined;
  const version = (data.data?.versions as FileVersionsResponse | undefined)?.items[0];
  const reconciliation = data.data?.versions.reconciliation;
  const storage = version?.storage_class ?? item?.storage_class;
  const expected = version?.expected_storage_class && version.expected_storage_class.toUpperCase() !== (storage ?? "STANDARD").toUpperCase()
    ? version.expected_storage_class : null;
  async function perform(fn: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await fn(); setRevision((value) => value + 1); onRefresh(); }
    catch (cause) { setError(errorMessage(cause, t)); }
    finally { setBusy(false); }
  }
  const recovery = item?.recovery;
  // Tier and expected readiness show once, in «Recovery time»; the progress
  // line keeps the state and the request time (#677).
  const recoveryFact = Boolean(item?.cloud_exists && storage && recovery?.tier);
  const recoveryDetails = recovery ? recoveryTimeline(recoveryFact ? { requested_at: recovery.requested_at } : recovery, t) : [];
  const pending = data.data?.jobs.groups?.filter((job) => job.action === "cloud-purge" && job.status === "pending_delay") ?? [];
  return <>
    <Sheet open={!deletion && !replace} onOpenChange={(open) => { if (!open && !busy) onClose(); }} title={target.item.name || target.item.path} description={`${target.vaultName} / ${target.item.path}`} closeLabel={t("ui.close")}>
      <div className="grid min-w-0 gap-4 break-words" aria-label={`${t("essential.details")} · ${target.vaultName} / ${target.item.path}`}>
        {data.isPending && <p role="status">{t("ui.loading")}</p>}{data.error && <p role="alert">{errorMessage(data.error, t)}</p>}
        {item && <>
          <section className="grid gap-3" data-testid="details-summary">
            <div className="flex flex-wrap items-center gap-2"><span className="sr-only">{t("essential.protection")}:</span><Badge {...itemStateBadge(item, t)} />{recovery?.active && <Badge state="restoring" label={t("state.recovering")} />}</div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
              <Fact label={t("details.on_server")}>{t(item.local_exists ? "details.present" : "details.absent")}</Fact>
              <Fact label={t("details.in_cloud")}>{t(item.cloud_exists ? "details.present" : "details.not_confirmed")}</Fact>
              <Fact label={t("essential.size")}>{formatBytes(Number((item.local_exists ? item.local_size : item.cloud_size) ?? 0))}</Fact>
              <Fact label={t("essential.modified")}>{formatDateTime(item.modified_at)}</Fact>
              <Fact label={t("essential.last_verified")}>{formatDateTime(version?.verified_at)}</Fact>
              <Fact label={t("essential.cloud_class")}>{storage ? <StorageBadge storage={storage === "DEEP_ARCHIVE" ? "deep-archive" : storage.startsWith("GLACIER") ? "glacier" : "standard"} label={t(`storage.${storage}`)} /> : "—"}</Fact>
              {/* A due lifecycle transition not observed yet: the class the plan expects (#731). */}
              {expected && <Fact label={t("details.expected_class")}>
                <span data-testid="expected-storage-class">{t(`storage.${expected}`)}</span>
                <span className="block text-xs text-muted">{t("details.expected_class_help")}</span>
              </Fact>}
              {/* Minimum Storage Duration from the Class Entry (#731). */}
              {version?.minimum_storage_until && <Fact label={t("details.minimum_until")}>
                <span data-testid="minimum-storage-until">{formatUtcDate(version.minimum_storage_until)}{version.storage_class_since_estimated ? ` (${t("details.estimated")})` : ""}</span>
              </Fact>}
              {Boolean(item.cloud_exists) && storage && <Fact label={t("details.recovery_time")}>{recovery?.tier ? recoveryTimeline({ tier: recovery.tier, ready_by: recovery.ready_by }, t).join(" · ") : t(recoveryTimeKey(storage))}</Fact>}
            </dl>
            {/* A Local Release is not a deletion on the server (#893, ADR-0058). */}
            {item.local_released_at && !item.local_exists && <p role="note" className="text-sm text-muted" data-testid="local-release-note">{t("details.local_released", { date: formatDateTime(item.local_released_at) })}</p>}
            {/* A Kept Cloud Key: the Current is still under an earlier name (ADR-0057, #880). */}
            {item.kept_cloud_key_path && <p role="note" className="text-sm break-all text-muted" data-testid="kept-cloud-key-note">{t("details.kept_cloud_key", { path: item.kept_cloud_key_path })}</p>}
            {/* A Recovery in progress is shown, never offered again (#646). */}
            {recovery?.active
              ? <p role="status" data-testid="recovery-progress">{[t("recovery.in_progress"), t(`recovery.state.${recovery.state}`), ...recoveryDetails].join(" · ")}</p>
              : <>
                {recovery?.state === "waiting_for_cloud" && <div role="note" className="grid gap-1" data-testid="recovery-progress"><p>{t("recovery.cloud_continues")}</p>{recoveryDetails.length > 0 && <p>{recoveryDetails.join(" · ")}</p>}</div>}
                {recovery?.state === "ready" && recovery.expires_at && <p role="note" data-testid="recovery-progress">{t("recovery.copy_until", { date: formatDateTime(recovery.expires_at) })}</p>}
                {item.recover_eligible && <Button className="w-fit" disabled={busy} onClick={onRecover}>{t("ui.row_action_recover")}</Button>}
              </>}
          </section>
          {item.state === "stopped" && <section role="note" className="grid justify-items-start gap-3 rounded-card border border-line p-3" data-testid="stopped-help"><p>{t("essential.stopped_help")}</p>
            {item.upload_eligible && <Button disabled={busy} onClick={() => void perform(() => api.upload({ path: item.path }))}>{t("essential.upload_now")}</Button>}
          </section>}
          {item.state === "excluded" && <section role="note" className="grid gap-1 rounded-card border border-line px-3 pt-3"><p>{t("essential.excluded_help")}</p>
            <MoreDetails label={t("ui.more_details")}>{t("essential.excluded_help.details")}</MoreDetails></section>}
          {item.in_excluded_folder && <section role="note" className="grid gap-1 rounded-card border border-line px-3 pt-3" data-testid="excluded-folder-help"><p>{t("essential.excluded_folder_help")} <a className="font-semibold text-ink underline" href={vaultSettingsUrl(target.vaultId, "exclusions")}>{t("exclusions.open_panel")}</a></p>
            <MoreDetails label={t("ui.more_details")}>{t("essential.excluded_folder_help.details")}</MoreDetails></section>}
          {item.state === "unsupported" && <section role="note" className="grid gap-1 rounded-card border border-line p-3" data-testid="unsupported-help"><p>{t(item.local_file_type === "symlink" ? "essential.unsupported_symlink_help" : "essential.unsupported_other_help")}</p>
            {item.local_file_type === "symlink" && <MoreDetails label={t("ui.more_details")}>{t("essential.unsupported_symlink_help.details")}</MoreDetails>}</section>}
          {item.state === "problem" && <section className="grid gap-3 rounded-card border border-[var(--state-problem-bg)] bg-red-soft/50 p-3"><h2 className="font-bold">{t("essential.open_problem")}</h2><p>{t(item.cloud_only_conflict ? "essential.conflict_help" : "essential.problem_help")}</p>
            {item.cloud_only_conflict ? <Button disabled={busy} variant="danger" onClick={() => setReplace(true)}>{t("essential.replace_cloud")}</Button> : item.upload_eligible ? <Button disabled={busy} onClick={() => void perform(() => api.upload({ path: item.path }))}>{t("essential.retry")}</Button> : null}
          </section>}
          {reconciliation?.pending && <section className="grid gap-3 rounded-card border border-line p-3"><h2 className="font-bold">{t("reconciliation.title")}</h2><p>{t("reconciliation.help")}</p><p>{t(`reconciliation.reason.${reconciliation.reason ?? "proof_unavailable"}`)}</p>
            <MoreDetails label={t("ui.more_details")}>{[detailsOf(t, `reconciliation.reason.${reconciliation.reason ?? "proof_unavailable"}`), detailsOf(t, "reconciliation.help")].filter(Boolean).join("\n")}</MoreDetails>{reconciliation.can_resume && <Button disabled={busy} onClick={() => void perform(() => api.reconcileUpload({ path: item.path }))}>{t("reconciliation.resume")}</Button>}</section>}
          {data.data?.versions.remediations?.map((resume) => <section key={resume.id} className="grid gap-2 rounded-card border border-line p-3">
            <h2 className="font-bold">{t("remediation.title")}: {t(`remediation.state.${resume.state}`)}</h2>
            <p>{t("remediation.target")}: {resume.archive_version_id ?? "—"}</p>
            {resume.reason && <p>{t("remediation.reason")}: {t(`reconciliation.reason.${resume.reason}`)}</p>}
            {resume.state !== "resolved" && <p>{t("remediation.help")}</p>}
            <MoreDetails label={t("ui.more_details")}>{[detailsOf(t, `reconciliation.reason.${resume.reason}`), resume.state !== "resolved" ? detailsOf(t, "remediation.help") : ""].filter(Boolean).join("\n")}</MoreDetails>
            {resume.state === "retrying" && <p>{t("remediation.retry", { count: resume.retry_count, at: formatDateTime(resume.due_at) })}</p>}
            {resume.resolved_by_job_id && <Button variant="secondary" onClick={() => setJobId(resume.resolved_by_job_id!)}>{t("remediation.resolved_by", { id: resume.resolved_by_job_id })}</Button>}
            {resume.current_job_id && !resume.resolved_by_job_id && <Button variant="secondary" onClick={() => setJobId(resume.current_job_id!)}>{t("remediation.job", { id: resume.current_job_id })}</Button>}
            {resume.can_resume && <Button disabled={busy} onClick={() => void perform(() => api.reconcileUpload({ path: item.path, remediation_id: resume.id }))}>{t("reconciliation.resume")}</Button>}
          </section>)}
          <details className="border-t border-line"><summary className="min-h-11 cursor-pointer py-3 font-semibold">{t("details.technical")}</summary>
            <dl className="grid gap-3 pb-2 text-sm">
              <Fact label={t("details.version_id")}><span className="break-all font-mono text-xs">{version?.provider_version_id ? String(version.provider_version_id) : "—"}</span></Fact>
              <Fact label={t("essential.integrity")}>{integrity(version?.integrity ?? item.integrity, t)}</Fact>
            </dl>
            <VerificationEvidence method={item.verification_method} requested={item.upload_verification_requested} fallback={item.verification_fallback_reason} egress={item.verification_egress_bytes} t={t} />
          </details>
          <details className="border-t border-line" onToggle={(event) => setHistoryOpen(event.currentTarget.open)}><summary className="min-h-11 cursor-pointer py-3 font-semibold">{t("remediation.history")}</summary>
            {history.isFetching && <p role="status">{t("ui.loading")}</p>}
            {history.error && <p role="alert">{errorMessage(history.error, t)}</p>}
            {history.data?.items.map((job) => <div key={job.id} className="grid gap-1 border-b border-line py-2">
              <Button variant="secondary" onClick={() => setJobId(job.id)}>{t("remediation.job", { id: job.id })} · {t(`operation.${job.status}`)}</Button>
              <p>{formatDateTime(job.requested_at)} · {job.message}</p>
              <MoreDetails label={t("ui.more_details")}>{jobDetails(t, job)}</MoreDetails>
              {job.remediation?.state === "resolved" && <p>{t("remediation.resolved_by", { id: job.remediation.resolved_by_job_id ?? 0 })}</p>}
            </div>)}
            {beforeId && <Button variant="secondary" onClick={() => setBeforeId(undefined)}>{t("remediation.recent")}</Button>}
            {history.data?.next_before_id && <Button variant="secondary" onClick={() => setBeforeId(history.data!.next_before_id!)}>{t("remediation.older")}</Button>}
          </details>
          {linkedJob.error && <p role="alert">{errorMessage(linkedJob.error, t)}</p>}
          {linkedJob.data && <section className="grid gap-2 rounded-card border border-line p-3">
            <h2>{t("remediation.job", { id: linkedJob.data.id })} · {t(`operation.${linkedJob.data.status}`)}</h2><p>{formatDateTime(linkedJob.data.requested_at)} · {linkedJob.data.message}</p>
            <MoreDetails label={t("ui.more_details")}>{jobDetails(t, linkedJob.data)}</MoreDetails>
            {linkedJob.data.remediation?.original_job_ids.map((id) => <Button key={id} variant="secondary" onClick={() => setJobId(id)}>{t("remediation.original", { id })}</Button>)}
            {linkedJob.data.remediation?.current_job_id && <Button variant="secondary" onClick={() => setJobId(linkedJob.data!.remediation!.current_job_id!)}>{t("remediation.job", { id: linkedJob.data.remediation.current_job_id })}</Button>}
          </section>}
          {pending.map((job) => <div key={job.id}><p>{t("essential.deletion_pending", { date: formatDateTime(job.pending_until) })}</p><Button disabled={busy} variant="secondary" onClick={() => void perform(() => api.cancelJobGroup(job.id, "cloud-purge"))}>{t("essential.cancel_deletion")}</Button></div>)}
          {item.type === "file" && item.state === "cloud_only" && !item.local_exists && !pending.length && <details className="border-t border-line"><summary className="min-h-11 cursor-pointer py-3 font-semibold text-destructive">{t("essential.danger_zone")}</summary><p className="mb-3 text-sm">{t("ui.cloud_purge_local_note")}</p><Button disabled={busy} variant="danger" onClick={() => void perform(async () => {
            const [settings, preview] = await Promise.all([api.cloudDeletionSettings(), api.previewCloudDeletion({ path: item.path })]); setDeletion({ settings, preview });
          })}>{t("ui.cloud_purge_title")}</Button></details>}
        </>}
        {error && <p role="alert">{error}</p>}
      </div>
    </Sheet>
    <ConfirmDialog open={replace} onOpenChange={setReplace} title={t("essential.replace_cloud")} description={t("essential.replace_warning")} confirmLabel={t("essential.replace_cloud")} cancelLabel={t("ui.cancel")} tone="danger" onConfirm={() => { setReplace(false); void perform(() => api.replaceCloudOnlyConflict(target.item.path)); }} />
    <CloudPurgeDialog open={Boolean(deletion)} onOpenChange={(open) => { if (!open && !busy) { setDeletion(null); setError(""); } }} path={target.item.path} vaultName={target.vaultName} settings={deletion?.settings ?? null} preview={deletion?.preview ?? null} t={t} busy={busy} error={deletion ? error : ""} onConfirm={(payload) => { if (!busy) void perform(async () => { await api.cloudPurge({ path: target.item.path, ...payload }); setDeletion(null); }); }} />
  </>;
}
