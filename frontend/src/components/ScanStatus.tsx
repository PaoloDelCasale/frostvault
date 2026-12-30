import type { StatsResponse } from "@/api";
import { ProgressBar } from "@/components/ProgressBar";
import { ScanBar } from "@/components/ScanBar";
import type { Adoption } from "@/lib/adoption";
import { formatRemaining } from "@/lib/remaining";
import { scanPercent } from "@/lib/scanProgress";
import { cn } from "@/lib/utils";
import { sinceMoment } from "@/lib/throughput";
import { formatBytes, formatDateTime, formatNumber } from "@/lib/format";

type Params = Record<string, string | number>;
type Runtime = StatsResponse["runtime"];
type Translate = (key: string, params?: Params) => string;

/** The steps of a scan, as the line below the bar names them (#930). */
const STEPS: Record<string, string> = {
  registration: "vault.scan.now_registration",
  traversal: "vault.scan.now_traversal",
  verification: "vault.scan.now_verification",
  cloud: "vault.scan.now_cloud",
  closing: "vault.scan.now_closing",
};
/** Source error causes the Owner reads translated; any other keeps its text. */
const CAUSES: Record<string, string> = {
  tree_changed: "vault.scan.cause.tree_changed",
  root_changed: "vault.scan.cause.root_changed",
  root_unavailable: "vault.scan.cause.root_unavailable",
  superseded: "vault.scan.cause.superseded",
  incomplete: "vault.scan.cause.incomplete",
  watcher_denied: "vault.scan.cause.watcher_denied",
};

function percent(done: number, total: number): number {
  return total > 0 ? (done / total) * 100 : 0;
}

/** Fingerprints read so far, by files and bytes; null before their count is known. */
function verification(runtime: Runtime, t: Translate): string | null {
  const total = Number(runtime.verify_files_total ?? 0);
  if (total <= 0) return null;
  return t("vault.scan.verification_detail", {
    files: formatNumber(Number(runtime.verify_files_done ?? 0)), total: formatNumber(total),
    bytes: formatBytes(Number(runtime.verify_bytes_done ?? 0)), total_bytes: formatBytes(Number(runtime.verify_bytes_total ?? 0)),
  });
}

/** What the scan is doing now, with what it has counted so far (#930). */
function currentStep(runtime: Runtime, t: Translate): string | null {
  const progress = runtime.scan_progress;
  if (!progress) return null;
  const { step, done, total } = progress;
  const counts = {
    registration: ["vault.scan.registration_detail", "vault.scan.registration_seen"],
    traversal: ["vault.scan.traversal_detail", "vault.scan.traversal_seen"],
    cloud: ["vault.scan.cloud_detail", "vault.scan.cloud_seen"],
  }[step as string];
  let detail: string | null = null;
  if (step === "verification") detail = verification(runtime, t);
  else if (counts && typeof done === "number") {
    const known = typeof total === "number" && total > 0 && done <= total;
    detail = known ? t(counts[0], { done: formatNumber(done), total: formatNumber(total) })
      : done > 0 ? t(counts[1], { done: formatNumber(done) }) : null;
  }
  const name = STEPS[step as string];
  return [name ? t(name) : null, detail].filter(Boolean).join(" · ");
}

/** Operations that hold a Vault, each with its name (#759). */
const OPERATIONS = new Set([
  "full_scan", "auto_admission", "identify_local_copies", "watcher_changes",
  "free_space", "recovery", "stop_protection", "reconnect",
]);

/**
 * A requested scan that waits for the Vault (#759): «Scansione in attesa di
 * ammissione automatica dei caricamenti dalle 17:30».
 */
function queuedScan(runtime: Runtime, t: Translate): string | null {
  if (runtime.scan_queued !== true) return null;
  const operation = runtime.scan_waiting_for;
  const since = runtime.scan_waiting_since;
  if (!operation || !since) return t("vault.scan.queued_starting");
  const { today, params } = sinceMoment(since);
  return t(today ? "vault.scan.queued" : "vault.scan.queued_earlier", {
    operation: t(`vault.operation.${OPERATIONS.has(operation) ? operation : "other"}`), ...params,
  });
}

/**
 * The running scan as one bar divided into its steps, from the registration of
 * the watches to the end (#930); then what its success changes (#711). The outcome of an
 * earlier failed scan stays below it, muted and with its cause translated:
 * a `source` error stays open until a scan succeeds, but it is the last
 * scan's outcome, not the current state (#691).
 */
export function ScanStatus({ runtime, t, adoption, unconfirmed = false }: {
  runtime: Runtime | undefined; t: Translate; adoption?: Adoption | null; unconfirmed?: boolean;
}) {
  if (!runtime) return null;
  const progress = runtime.scan_progress;
  // The watches register before the scan takes the Vault: it has begun already.
  const scanning = runtime.scanning === true || Boolean(progress);
  const stored = runtime.last_error_source;
  const failedAt = runtime.last_error_source_at;
  const failed = Boolean(stored && failedAt);
  const queued = progress && runtime.scanning !== true ? null : queuedScan(runtime, t);
  if (!scanning && !failed && !queued) return null;
  const cause = runtime.last_error_source_cause;
  const reached = scanPercent(progress);
  const step = currentStep(runtime, t);
  const seconds = progress?.remaining_seconds;
  return <div className="grid gap-2 pb-2 text-sm" data-testid="scan-status" role="status">
    {queued && <p className="font-semibold" data-testid="scan-queued">{queued}</p>}
    {scanning && <section className="grid gap-2 rounded-card border border-line bg-surface p-3" data-testid="scan-in-progress">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="font-bold">{t("vault.scan.panel_title")}</h2>
        {reached !== null && <span className="font-bold tabular-nums" data-testid="scan-percent">{reached}%</span>}
      </div>
      <ScanBar progress={progress} label={t("vault.scan.panel_title")} t={t} />
      {step && <p data-testid="scan-step">{step}</p>}
      {typeof seconds === "number" && <p className="text-muted" data-testid="scan-remaining">{formatRemaining(seconds / 60, t)}</p>}
      {adoption && adoption.total > 0 && <div className="grid gap-1 border-t border-line pt-2" data-testid="adoption-progress">
        <p className="text-muted">{t("vault.adoption.in_cloud", { count: formatNumber(adoption.inCloud), total: formatNumber(adoption.total) })}</p>
        <ProgressBar value={percent(adoption.inCloud, adoption.total)} className="max-w-md" />
      </div>}
      {(failed || unconfirmed) && <p className="text-muted" data-testid="scan-after">
        {t(failed ? "vault.scan.after_resolves" : "vault.scan.after_confirms")}</p>}
    </section>}
    {failed && <p className={cn(scanning ? "text-muted" : "text-ink")} data-testid="scan-last-failed">
      {t("vault.scan.previous_failed", {
        at: formatDateTime(failedAt as string),
        cause: cause && Object.hasOwn(CAUSES, cause) ? t(CAUSES[cause]) : String(stored),
      })}
      {scanning && <> · {t("vault.scan.previous_failed_resolving")}</>}
    </p>}
  </div>;
}
