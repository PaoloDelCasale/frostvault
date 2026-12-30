import type { ScanProgress } from "@/api";
import { scanPercent } from "@/lib/scanProgress";
import { cn } from "@/lib/utils";

type Translate = (key: string, params?: Record<string, string | number>) => string;

const TRACK = "block overflow-hidden rounded-badge bg-[var(--progress-track)]";
const FILL = "block h-full rounded-[inherit] bg-[linear-gradient(90deg,var(--progress-fill-end),var(--progress-fill-start))]";

/** Short names of the steps, under their part of the bar. */
const LABELS: Record<string, string> = {
  registration: "vault.scan.step_registration",
  traversal: "vault.scan.step_traversal",
  verification: "vault.scan.step_verification",
  cloud: "vault.scan.step_cloud",
  closing: "vault.scan.step_closing",
};

/**
 * The one bar of a running scan (#930, ADR-0064). Divided into its steps, each
 * as wide as the time it takes; `thin` is the undivided one of the Overview.
 * Without a percentage it only says that something is running.
 */
export function ScanBar({ progress, label, t, thin = false, className }: {
  progress: ScanProgress | null | undefined; label: string; t: Translate; thin?: boolean; className?: string;
}) {
  const percent = scanPercent(progress);
  const steps = progress?.steps ?? [];
  const height = thin ? "h-1" : "h-2";
  return <span role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent ?? undefined}
    className={cn("block w-full", className)}>
    {percent === null ? <span className={cn(TRACK, height)} data-testid="scan-bar-indeterminate">
      <span className={cn(FILL, "mx-auto w-1/3 animate-pulse motion-reduce:animate-none")} />
    </span> : thin || steps.length === 0 ? <span className={cn(TRACK, height)}>
      <span className={cn(FILL, "transition-[width] duration-[450ms] ease-out")} style={{ width: `${progress?.percent ?? 0}%` }} />
    </span> : <span className="flex gap-1">
      {steps.map(({ step, share, filled }) => <span key={step} className="grid content-start gap-1" style={{ flex: `${share} 1 0%` }}
        data-testid={`scan-step-${step}`} data-current={step === progress?.step || undefined}>
        <span className={cn(TRACK, height)}>
          <span className={cn(FILL, "transition-[width] duration-[450ms] ease-out")} style={{ width: `${filled}%` }} />
        </span>
        <span className={cn("text-[11.5px] whitespace-nowrap", step === progress?.step ? "font-bold text-green" : "text-muted")}>
          {LABELS[step] ? t(LABELS[step]) : step}</span>
      </span>)}
    </span>}
  </span>;
}
