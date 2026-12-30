import { useEffect, useId, useState, type FormEvent } from "react";

import type { CloudDeletionPreview, CloudDeletionSettings } from "@/api";
import { Dialog } from "@/components/Dialog";
import { FormField, FormInput } from "@/components/FormField";
import { MinimumStorageNote } from "@/components/MinimumStorageNote";
import { MoreDetails } from "@/components/MoreDetails";
import { RetentionLockNote } from "@/components/RetentionLockNote";
import { Button } from "@/components/ui/button";

import { useMoney } from "@/money";
import { minimumStorageDetails } from "@/lib/minimumStorage";
import { formatBytes, pickDurationUnit } from "@/lib/format";

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** Skip reasons of a folder selection (#723), in the server's order. */
const SKIP_REASONS = ["present_locally", "not_on_server", "not_excluded", "pending_work", "pending_cleanup", "conflict", "not_verified", "no_exact_version"] as const;

/**
 * One block, three rows (#725): what is deleted, what «Only Cloud Duplicates»
 * keeps, what is skipped. Counts go to `t` as numbers so plural keys resolve.
 * The files to delete that «Free local space» left only in the cloud are
 * named apart (#893): the Owner chose to keep them there.
 */
function DeletionSummary({ preview, t }: { preview: CloudDeletionPreview; t: Translate }) {
  const selection = preview.mode === "selection";
  const skipped = (preview.skipped ?? {}) as Record<string, number>;
  const reasons = SKIP_REASONS.filter((reason) => Number(skipped[reason] ?? 0) > 0)
    .map((reason) => t(`ui.cloud_purge_skip.${reason}`, { count: Number(skipped[reason]) }));
  const items = preview.duplicates_only
    ? t("ui.cloud_purge_duplicates", { count: preview.object_count })
    : t("ui.cloud_purge_object", { count: preview.object_count });
  const split = selection && !preview.duplicates_only && preview.duplicate_count > 0 && preview.no_local_copy_count > 0;
  const excluded = selection && preview.duplicates_only ? preview.no_local_copy_count : 0;
  const released = preview.released_count;
  const row = "grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-3";
  return <dl className="grid gap-1.5 rounded-lg border border-line bg-canvas p-3 text-sm" data-testid="cloud-purge-summary">
    {preview.object_count > 0 ? <div className={row} data-testid="cloud-purge-preview">
      <dt className="text-muted">{t("ui.cloud_purge_row_delete")}</dt>
      <dd className="grid gap-0.5">
        <strong className="font-bold text-ink tabular-nums">{t("ui.cloud_purge_amount", { items, bytes: formatBytes(preview.byte_count) })}</strong>
        {split ? <span className="text-muted tabular-nums" data-testid="cloud-purge-split">
          {`${t("ui.cloud_purge_duplicates", { count: preview.duplicate_count })} · ${t("ui.cloud_purge_no_local_copy", { count: preview.no_local_copy_count })}`}
        </span> : null}
        {released > 0 ? <span className="text-muted tabular-nums" data-testid="cloud-purge-released">
          {t("ui.cloud_purge_released", { count: released })}
        </span> : null}
      </dd>
    </div> : null}
    {excluded > 0 ? <div className={row} data-testid="cloud-purge-excluded">
      <dt className="text-muted">{t("ui.cloud_purge_row_excluded")}</dt>
      <dd><strong className="font-bold text-ink tabular-nums">{t("ui.cloud_purge_no_local_copy", { count: excluded })}</strong>{" "}
        <span className="text-muted">({t("ui.cloud_purge_excluded_note")})</span></dd>
    </div> : null}
    {selection && reasons.length ? <div className={row} data-testid="cloud-purge-skipped">
      <dt className="text-muted">{t("ui.cloud_purge_row_skipped")}</dt>
      <dd className="font-bold text-ink tabular-nums">{reasons.join(", ")}</dd>
    </div> : null}
  </dl>;
}

function formatDelay(seconds: number, t: Translate): string {
  // One day reads as «24 hours».
  const { value, unit } = seconds > 86400
    ? { value: Math.round(seconds / 86400), unit: "days" }
    : pickDurationUnit(seconds);
  return t(`ui.duration_${unit}`, { count: value });
}

export type CloudPurgeDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  path: string;
  isDirectory?: boolean;
  vaultName: string;
  settings: CloudDeletionSettings | null;
  preview: CloudDeletionPreview | null;
  t: Translate;
  /** The deletion request is running: the dialog keeps itself and its fields locked. */
  busy?: boolean;
  /** Failure of the last request, shown inside the dialog (#651). */
  error?: string;
  /** «Only Cloud Duplicates» (#723): shown when the caller can re-preview on change. */
  duplicatesOnly?: boolean;
  onDuplicatesOnlyChange?: (value: boolean) => void;
  /** The files are excluded and stay on the server (ADR-0061): they lose their backup, not their content. */
  excludedFiles?: boolean;
  /** A new preview is loading: confirmation waits for it. */
  previewing?: boolean;
  onConfirm: (payload: {
    reason: string;
    confirmation: string;
  }) => void;
};

export function CloudPurgeDialog({
  open,
  onOpenChange,
  path,
  isDirectory = false,
  vaultName,
  settings,
  preview,
  t,
  busy = false,
  error = "",
  duplicatesOnly = false,
  onDuplicatesOnlyChange,
  excludedFiles = false,
  previewing = false,
  onConfirm,
}: CloudPurgeDialogProps) {
  const id = useId();
  const [reason, setReason] = useState("");
  const [confirmation, setConfirmation] = useState("");

  useEffect(() => {
    if (!open) {
      setReason("");
      setConfirmation("");
    }
  }, [open]);

  const { approx } = useMoney();
  const delaySeconds = excludedFiles ? settings?.excluded_files_delay_seconds : settings?.purge_delay_seconds;
  const delay = delaySeconds == null ? null : formatDelay(delaySeconds, t);

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy || previewing || confirmation !== vaultName || !preview || !preview.object_count) return;
    onConfirm({
      reason: reason.trim(),
      confirmation,
    });
  }

  const details = preview && !previewing && preview.object_count > 0
    ? [...minimumStorageDetails(preview.minimum_storage, t, "files", approx), ...(preview.retention_lock?.locked_count ? [t("retention_lock.estimate")] : [])]
    : [];

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={t("ui.cloud_purge_title")}
      closeLabel={t("ui.close")}
      description={t(excludedFiles ? "ui.cloud_purge_intro_excluded" : "ui.cloud_purge_intro")}
      className="w-[min(28rem,calc(100%-1.75rem))]"
    >
      <form className="grid gap-3" onSubmit={handleSubmit} data-testid="cloud-purge-form">
        <p className="break-all text-sm font-semibold text-ink" data-testid="cloud-purge-scope">
          {t("ui.cloud_purge_scope", { scope: `${path}${isDirectory ? "/" : ""}` })}
        </p>
        {onDuplicatesOnlyChange ? (
          <label className="flex min-h-11 items-start gap-3 text-sm" htmlFor={`${id}-duplicates`}>
            <input
              id={`${id}-duplicates`}
              type="checkbox"
              role="switch"
              className="mt-0.5 size-5 shrink-0 accent-[var(--green)]"
              checked={duplicatesOnly}
              disabled={busy || previewing}
              onChange={(event) => onDuplicatesOnlyChange(event.target.checked)}
              data-testid="cloud-purge-duplicates-only"
            />
            <span className="grid gap-0.5">
              <span className="font-semibold">{t("ui.cloud_purge_duplicates_only")}</span>
              <span className="text-muted">{t("ui.cloud_purge_duplicates_only_help")}</span>
            </span>
          </label>
        ) : null}
        {previewing ? <p role="status" className="text-sm text-muted" data-testid="cloud-purge-previewing">{t("ui.cloud_purge_previewing")}</p> : null}
        {preview && !previewing && !preview.object_count ? (
          <p className="text-sm font-semibold" data-testid="cloud-purge-nothing">{t("ui.cloud_purge_nothing")}</p>
        ) : null}
        {preview && !previewing && (preview.object_count > 0 || preview.mode === "selection") ? <DeletionSummary preview={preview} t={t} /> : null}
        {preview && !previewing && preview.object_count > 0 ? <MinimumStorageNote amount={preview.minimum_storage} t={t} testId="cloud-purge-minimum" /> : null}
        {preview && !previewing && preview.object_count > 0 ? <RetentionLockNote amount={preview.retention_lock} t={t} testId="cloud-purge-retention-lock" /> : null}
        {delay != null ? (
          <p className="text-sm font-semibold" data-testid="cloud-purge-delay">
            {t("ui.cloud_purge_delay", { delay })}
          </p>
        ) : null}
        <FormField
          label={t("ui.cloud_purge_confirm_label", { vault: vaultName })}
          htmlFor={`${id}-confirm`}
        >
          <FormInput
            id={`${id}-confirm`}
            value={confirmation}
            onChange={(event) => setConfirmation(event.target.value)}
            disabled={busy}
            required
            minLength={1}
            data-testid="cloud-purge-confirmation"
            placeholder={vaultName}
          />
        </FormField>
        <MoreDetails label={t("ui.more_details")} testId="cloud-purge-details">
          <p data-testid="cloud-purge-local-note">{t(excludedFiles ? "ui.cloud_purge_local_note_excluded" : "ui.cloud_purge_local_note")}</p>
          {details.map((line) => <p key={line}>{line}</p>)}
          <FormField label={t("ui.cloud_purge_reason")} htmlFor={`${id}-reason`}>
            <FormInput
              id={`${id}-reason`}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              disabled={busy}
              maxLength={500}
              data-testid="cloud-purge-reason"
            />
          </FormField>
        </MoreDetails>
        {error ? (
          <p role="alert" className="text-sm font-semibold text-destructive" data-testid="cloud-purge-error">
            {error}
          </p>
        ) : null}
        <div className="mt-2 flex items-stretch justify-end gap-2">
          <Button
            type="button"
            variant="secondary"
            className="min-h-11 min-w-11"
            disabled={busy}
            onClick={() => onOpenChange(false)}
          >
            {t("ui.cancel")}
          </Button>
          <Button
            type="submit"
            variant="danger"
            className="min-h-11 min-w-0 shrink whitespace-normal text-center"
            disabled={busy || previewing || delay == null || !preview || !preview.object_count || confirmation !== vaultName}
            aria-busy={busy || undefined}
            data-testid="cloud-purge-submit"
          >
            {busy ? t("ui.cloud_purge_scheduling") : delay == null ? t("files.cloud_purge") : t("ui.cloud_purge_submit", { delay })}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
