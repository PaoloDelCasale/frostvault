/* eslint-disable react-refresh/only-export-components -- outcome helper is tested with the section. */

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, downloadGeneralMetadataBackup, fetchGeneralMetadataBackups, runGeneralMetadataBackup, type MetadataBackupDownload, type MetadataBackupRun, type MetadataBackupStatus, type MetadataBackupVerification } from "@/api";
import { Badge, type BadgeState } from "@/components/Badge";
import { MoreDetails } from "@/components/MoreDetails";
import { SettingsRow } from "@/components/SettingsRow";
import { Button } from "@/components/ui/button";
import type { I18nContextValue } from "@/i18n/context";
import { useI18n } from "@/i18n/useI18n";
import { formatDate, formatDateTime } from "@/lib/format";
import { errorMessage } from "@/lib/errorMessage";

export type MetadataBackupOutcome =
  | "full_off_host"
  | "local_only"
  | "failed"
  | "pending"
  | "unknown";

/** Backups listed open; the older ones wait behind one tap. */
const RECENT_RUNS = 3;

const ELIGIBLE_DOWNLOAD_STATUSES = new Set(["succeeded", "verified"]);

export function metadataBackupOutcome(
  run: Pick<MetadataBackupRun, "status" | "s3_key">,
): MetadataBackupOutcome {
  const status = run.status.toLowerCase();
  if (status === "failed") return "failed";
  if (status === "pending" || status === "running") return "pending";
  if (ELIGIBLE_DOWNLOAD_STATUSES.has(status)) {
    return run.s3_key ? "full_off_host" : "local_only";
  }
  return "unknown";
}

function outcomeBadgeState(outcome: MetadataBackupOutcome): BadgeState {
  switch (outcome) {
    case "full_off_host":
      return "both";
    case "local_only":
      return "local_only";
    case "pending":
      return "restoring";
    case "failed":
    case "unknown":
      return "missing";
  }
}

function failureMessage(
  reason: unknown,
  fallback: string,
  translate: (key: string) => string,
): string {
  // Network failures and API errors get the shared localized text (#651);
  // anything else without a message keeps this section's own fallback.
  if (reason instanceof ApiError || reason instanceof TypeError) {
    return errorMessage(reason, translate);
  }
  return reason instanceof Error && reason.message ? reason.message : fallback;
}

function isValidChecksum(value: string | null): boolean {
  return Boolean(value && /^[a-f0-9]{64}$/i.test(value.trim()));
}

function sha256Hex(buffer: ArrayBuffer): string {
  return Array.from(new Uint8Array(buffer), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

/**
 * Verify every integrity signal before an object URL is created. A missing or
 * malformed signal is an integrity failure, not permission to continue.
 */
export async function verifyMetadataBackupIntegrity(
  run: Pick<MetadataBackupRun, "digest_sha256">,
  artifact: MetadataBackupDownload,
  translate: (key: string) => string,
): Promise<void> {
  const expectedChecksum = run.digest_sha256?.trim().toLowerCase() ?? null;
  if (!isValidChecksum(expectedChecksum)) {
    throw new Error(translate("general.metadata_backups_integrity_error"));
  }

  const responseChecksum = artifact.checksumSha256?.trim().toLowerCase() ?? null;
  if (!isValidChecksum(responseChecksum)) {
    throw new Error(translate("general.metadata_backups_integrity_error"));
  }
  if (responseChecksum !== expectedChecksum) {
    throw new Error(translate("general.metadata_backups_checksum_mismatch"));
  }

  const subtle = globalThis.crypto?.subtle;
  if (!subtle || typeof subtle.digest !== "function") {
    throw new Error(translate("general.metadata_backups_integrity_unavailable"));
  }

  let actualChecksum: string;
  try {
    const body = await artifact.blob.arrayBuffer();
    actualChecksum = sha256Hex(await subtle.digest("SHA-256", body));
  } catch {
    throw new Error(translate("general.metadata_backups_integrity_unavailable"));
  }
  if (actualChecksum !== expectedChecksum) {
    throw new Error(translate("general.metadata_backups_checksum_mismatch"));
  }
}

/** When the next automatic verification is due, or that it is disabled. */
function expectedVerification(
  verification: MetadataBackupVerification,
  t: I18nContextValue["t"],
): string {
  return verification.automatic && verification.next_verification_at
    ? t("general.metadata_backups_verification_expected", {
        at: formatDateTime(verification.next_verification_at),
      })
    : t("general.metadata_backups_verification_disabled");
}

/** Where the off-host copies go: the System Bucket, or why there is none (#734). */
function SystemBucketSummary({ status }: { status: MetadataBackupStatus }) {
  const { t } = useI18n();
  const bucket = status.system_bucket;
  const text = bucket
    ? t(bucket.ready
        ? "general.metadata_backups_system_bucket"
        : "general.metadata_backups_system_bucket_pending",
      { name: bucket.name, region: bucket.region })
    : status.off_host === false
      ? t("general.metadata_backups_local_only_mode")
      : status.off_host
        ? t("general.metadata_backups_system_bucket_missing")
        : null;
  return text ? <p className="break-words text-sm" data-testid="metadata-backups-system-bucket">
    {text}
  </p> : null;
}

/** The last verified backup and, when newer, the most recent one (#648). */
function VerificationSummary({ verification }: { verification: MetadataBackupVerification }) {
  const { t } = useI18n();
  const verified = verification.last_verified;
  const latest = verification.latest;
  return <div className="grid gap-1 text-sm" data-testid="metadata-backups-verification">
    <p className="font-semibold">
      {t("essential.last_verified_backup")}:{" "}
      {verified && verified.created_at && verified.verified_at
        ? t("general.metadata_backups_summary_verified", {
            id: verified.id,
            created: formatDateTime(verified.created_at),
            at: formatDateTime(verified.verified_at),
          })
        : t("essential.not_available")}
    </p>
    {latest && latest.created_at && latest.id !== verified?.id ? <p className="text-muted">
      {t("general.metadata_backups_summary_latest", {
        id: latest.id,
        created: formatDateTime(latest.created_at),
        expected: expectedVerification(verification, t),
      })}
    </p> : null}
  </div>;
}

/** The row's state: a failure or a copy that never left the server comes before the dates. */
function backupState(status: MetadataBackupStatus, t: I18nContextValue["t"]): { text: string; attention: boolean } {
  const last = status.last_run;
  const verified = status.verification?.last_verified;
  if (!last) return { text: t("system.state_backup_never"), attention: true };
  const outcome = metadataBackupOutcome(last);
  if (outcome === "failed") return { text: t("system.state_backup_failed"), attention: true };
  if (outcome === "pending") return { text: t("system.state_backup_running"), attention: false };
  if (outcome === "local_only") return { text: t("system.state_backup_local"), attention: true };
  return verified?.verified_at
    ? { text: t("system.state_backup_verified", { date: formatDate(verified.verified_at) }), attention: false }
    : { text: t("system.state_backup_done", { date: formatDate(last.created_at) }), attention: false };
}

function BackupRun({ run, verification, downloading, disabled, onDownload }: {
  run: MetadataBackupRun; verification: MetadataBackupVerification | undefined;
  downloading: boolean; disabled: boolean; onDownload: () => void;
}) {
  const { t } = useI18n();
  const outcome = metadataBackupOutcome(run);
  const status = run.status.toLowerCase();
  const headingId = `metadata-backup-${run.id}`;
  return <li>
    <article aria-labelledby={headingId} className="grid min-w-0 gap-2 rounded-card border border-line p-4 text-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h4 id={headingId} className="font-semibold">{t("general.metadata_backups_run_label", { id: run.id })}</h4>
        <Badge state={outcomeBadgeState(outcome)} label={t(`general.metadata_backups_outcome_${outcome}`)} />
      </div>
      <p><time dateTime={run.created_at}>{formatDateTime(run.created_at)}</time></p>
      <p className="break-words text-muted">
        {run.verified_at
          ? <>{t("general.metadata_backups_verified")} · <time dateTime={run.verified_at}>{formatDateTime(run.verified_at)}</time></>
          : <>{t("general.metadata_backups_not_verified")}
            {verification && status === "succeeded" ? <> · {run.id === verification.pending_run_id
              ? expectedVerification(verification, t)
              : t("general.metadata_backups_verification_not_scheduled")}</> : null}</>}
      </p>
      {run.error_message ? <p className="break-words rounded-[10px] border border-line bg-canvas p-3">
        <strong>{t(status === "succeeded"
          ? "general.metadata_backups_remote_cleanup_failed"
          : "general.metadata_backups_failure_reason")}: </strong>
        {run.error_message}
      </p> : null}
      {ELIGIBLE_DOWNLOAD_STATUSES.has(status) ? <Button type="button" variant="secondary" className="w-fit" disabled={disabled} onClick={onDownload}>
        {t(downloading ? "general.metadata_backups_downloading" : "general.metadata_backups_download")}
      </Button> : null}
      <MoreDetails label={t("ui.more_details")}>
        <p>{run.backend}</p>
        <p>{t("general.metadata_backups_checksum")}: <span className="break-all font-mono text-xs">{run.digest_sha256 ?? t("general.metadata_backups_checksum_unavailable")}</span></p>
      </MoreDetails>
    </article>
  </li>;
}

export function MetadataBackupsSection() {
  const { t } = useI18n();
  const translateRef = useRef(t);
  translateRef.current = t;
  const [status, setStatus] = useState<MetadataBackupStatus | null>(null);
  const [runs, setRuns] = useState<MetadataBackupRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [runPending, setRunPending] = useState(false);
  const [runError, setRunError] = useState("");
  const [runMessage, setRunMessage] = useState("");
  const [downloadingId, setDownloadingId] = useState<number | null>(null);
  const [downloadError, setDownloadError] = useState("");

  const load = useCallback(async (): Promise<boolean> => {
    setLoading(true);
    setListError("");
    try {
      const response = await fetchGeneralMetadataBackups();
      setStatus(response.status);
      setRuns(response.runs ?? []);
      return true;
    } catch (reason) {
      setStatus(null);
      setRuns([]);
      setListError(
        failureMessage(reason, translateRef.current("general.metadata_backups_load_error"), translateRef.current),
      );
      return false;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleRun() {
    setRunPending(true);
    setRunError("");
    setRunMessage("");
    let runSucceeded = false;
    try {
      await runGeneralMetadataBackup();
      runSucceeded = true;
    } catch (reason) {
      setRunError(
        failureMessage(reason, translateRef.current("general.metadata_backups_run_error"), translateRef.current),
      );
    } finally {
      // The endpoint is synchronous. Refresh on both success and failure so a
      // recorded failed run is visible without inventing a polling API.
      const refreshed = await load();
      if (runSucceeded && refreshed) {
        setRunMessage(translateRef.current("general.metadata_backups_run_success"));
      }
      setRunPending(false);
    }
  }

  async function handleDownload(run: MetadataBackupRun) {
    setDownloadingId(run.id);
    setDownloadError("");
    try {
      const artifact = await downloadGeneralMetadataBackup(run.id);
      await verifyMetadataBackupIntegrity(run, artifact, t);

      if (typeof URL.createObjectURL !== "function") {
        throw new Error(t("general.metadata_backups_download_error"));
      }
      const objectUrl = URL.createObjectURL(artifact.blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = artifact.filename;
      anchor.rel = "noopener";
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (reason) {
      setDownloadError(
        failureMessage(
          reason,
          translateRef.current("general.metadata_backups_download_error"),
          translateRef.current,
        ),
      );
    } finally {
      setDownloadingId(null);
    }
  }

  const state = status ? backupState(status, t) : listError ? { text: t("system.state_unreadable"), attention: true } : null;
  const list = (items: MetadataBackupRun[], label: string) => <ul aria-label={label} className="grid gap-3">
    {items.map((run) => <BackupRun key={run.id} run={run} verification={status?.verification}
      downloading={downloadingId === run.id} disabled={downloadingId !== null} onDownload={() => void handleDownload(run)} />)}
  </ul>;
  const failure = "break-words text-sm font-bold text-[var(--state-local-fg)]";

  return <SettingsRow id="metadata-backups" title={t("general.metadata_backups_heading")} summary={t("general.metadata_backups_subtitle")}
    state={state?.text} attention={state?.attention} more={t("general.metadata_backups_subtitle.details")}>
    <div className="grid min-w-0 gap-4" aria-busy={loading || runPending}>
      {status?.verification ? <VerificationSummary verification={status.verification} /> : null}
      {status ? <SystemBucketSummary status={status} /> : null}
      <Button type="button" variant="primary" className="w-fit" disabled={runPending} onClick={() => void handleRun()}>
        {t(runPending ? "general.metadata_backups_running" : "general.metadata_backups_run")}
      </Button>
      {runPending ? <div role="status" aria-live="polite" className="grid gap-2">
        <progress aria-label={t("general.metadata_backups_progress")} className="h-2 w-full accent-green" />
        <p className="text-sm font-bold text-muted">{t("general.metadata_backups_progress")}</p>
      </div> : null}
      {runMessage ? <p role="status" aria-live="polite" className="text-sm font-bold text-green">{runMessage}</p> : null}
      {runError ? <p role="alert" className={failure}>{runError}</p> : null}
      {downloadError ? <p role="alert" className={failure}>{downloadError}</p> : null}

      {loading ? <p role="status" className="text-sm text-muted">{t("general.metadata_backups_loading")}</p>
        : listError ? <div className="grid gap-3">
          <p role="alert" className={failure}>{listError}</p>
          <Button type="button" variant="secondary" className="w-fit" onClick={() => void load()}>{t("general.metadata_backups_retry")}</Button>
        </div>
          : runs.length === 0 ? <p className="text-sm text-muted">{t("general.metadata_backups_empty")}</p>
            : <>
              {list(runs.slice(0, RECENT_RUNS), t("general.metadata_backups_list_label"))}
              {runs.length > RECENT_RUNS ? <MoreDetails label={t("general.metadata_backups_older")}>
                {list(runs.slice(RECENT_RUNS), t("general.metadata_backups_older"))}
              </MoreDetails> : null}
            </>}
    </div>
  </SettingsRow>;
}
