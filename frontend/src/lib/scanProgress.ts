import type { ScanProgress } from "@/api";

/** Whole percent, rounded down: a running scan never reads 100%. */
export function scanPercent(progress: ScanProgress | null | undefined): number | null {
  return typeof progress?.percent === "number" ? Math.floor(progress.percent) : null;
}
