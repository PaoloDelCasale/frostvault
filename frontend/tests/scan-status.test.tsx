import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { StatsResponse } from "@/api";
import { ScanStatus } from "@/components/ScanStatus";
import { formatDayMonth, formatNumber, formatTimeOfDay } from "@/lib/format";

// Echo the key and its params, so the test reads what the component asked for.
const t = (key: string, params?: Record<string, string | number>) =>
  params ? `${key} ${JSON.stringify(params)}` : key;
type Progress = NonNullable<StatsResponse["runtime"]["scan_progress"]>;
const progress = (values: Partial<Progress>): Progress =>
  ({ step: "traversal", done: null, total: null, percent: null, remaining_seconds: null, steps: [], ...values });
/** Half way through the folders, after the registration. */
const HALF = progress({
  step: "traversal", done: 96000, total: 142000, percent: 53.4, remaining_seconds: 118,
  steps: [
    { step: "registration", share: 21, filled: 100 }, { step: "traversal", share: 47, filled: 68 },
    { step: "cloud", share: 24, filled: 0 }, { step: "closing", share: 8, filled: 0 },
  ],
});

describe("ScanStatus (#691, #711, #930)", () => {
  it("renders nothing for an idle, healthy Vault", () => {
    const { container } = render(<ScanStatus runtime={{ scanning: false, last_error_source: null }} t={t} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says what a queued scan waits for and since when (#759)", () => {
    const since = new Date(Date.now() - 60_000).toISOString();
    const { unmount } = render(<ScanStatus t={t} runtime={{
      scanning: false, scan_queued: true, scan_queued_at: since,
      scan_waiting_for: "identify_local_copies", scan_waiting_since: since,
    }} />);
    const at = new Date(since);
    const sameDay = at.toDateString() === new Date().toDateString();
    expect(screen.getByTestId("scan-queued")).toHaveTextContent(`${sameDay ? "vault.scan.queued" : "vault.scan.queued_earlier"} ${JSON.stringify({
      operation: "vault.operation.identify_local_copies", time: formatTimeOfDay(at), date: formatDayMonth(at) })}`);
    expect(screen.queryByTestId("scan-in-progress")).toBeNull();
    unmount();
    // Another day also names the date, like «Fermo dal …».
    const earlier = new Date(Date.now() - 3 * 24 * 60 * 60_000).toISOString();
    render(<ScanStatus t={t} runtime={{
      scanning: false, scan_queued: true, scan_waiting_for: "auto_admission", scan_waiting_since: earlier,
    }} />);
    expect(screen.getByTestId("scan-queued")).toHaveTextContent(`vault.scan.queued_earlier ${JSON.stringify({
      operation: "vault.operation.auto_admission", time: formatTimeOfDay(new Date(earlier)), date: formatDayMonth(new Date(earlier)) })}`);
  });

  it("names an unknown operation generically, and a free Vault as a scan about to start (#759)", () => {
    const { unmount } = render(<ScanStatus t={t} runtime={{
      scanning: false, scan_queued: true, scan_waiting_for: "mystery", scan_waiting_since: "2026-11-17T17:30:00Z",
    }} />);
    expect(screen.getByTestId("scan-queued")).toHaveTextContent("vault.operation.other");
    unmount();
    render(<ScanStatus t={t} runtime={{ scanning: false, scan_queued: true, scan_waiting_for: null, scan_waiting_since: null }} />);
    expect(screen.getByTestId("scan-queued")).toHaveTextContent("vault.scan.queued_starting");
  });

  it("shows one bar divided into the steps, the percentage and the time left (#930)", () => {
    render(<ScanStatus t={t} runtime={{ scanning: true, scan_progress: HALF }} />);
    const bar = within(screen.getByTestId("scan-in-progress")).getByRole("progressbar", { name: "vault.scan.panel_title" });
    expect(bar).toHaveAttribute("aria-valuenow", "53");
    expect(screen.getByTestId("scan-percent")).toHaveTextContent("53%");
    const steps = within(bar).getAllByTestId(/^scan-step-/);
    expect(steps.map((item) => item.dataset.testid)).toEqual(
      ["scan-step-registration", "scan-step-traversal", "scan-step-cloud", "scan-step-closing"]);
    // As wide as the time each takes, and only the current one stands out.
    expect(steps[1].style.flexGrow).toBe("47");
    expect(steps.filter((item) => item.dataset.current).map((item) => item.dataset.testid)).toEqual(["scan-step-traversal"]);
    expect(screen.getByTestId("scan-step")).toHaveTextContent(
      `vault.scan.now_traversal · vault.scan.traversal_detail ${JSON.stringify({ done: formatNumber(96000), total: formatNumber(142000) })}`);
    expect(screen.getByTestId("scan-remaining")).toHaveTextContent('vault.scan.remaining_minutes {"count":2}');
  });

  it("shows the registration of the watches before the scan takes the Vault (#930)", () => {
    render(<ScanStatus t={t} runtime={{
      scanning: false, scan_queued: true, scan_waiting_for: null, scan_waiting_since: null,
      scan_progress: progress({ step: "registration", done: 4700, total: 10900, percent: 9, remaining_seconds: 5400 }),
    }} />);
    expect(screen.getByTestId("scan-step")).toHaveTextContent(
      `vault.scan.now_registration · vault.scan.registration_detail ${JSON.stringify({ done: formatNumber(4700), total: formatNumber(10900) })}`);
    expect(screen.getByTestId("scan-remaining")).toHaveTextContent('vault.scan.remaining_hours {"count":1.5}');
    // It has begun: not "about to start" as well.
    expect(screen.queryByTestId("scan-queued")).toBeNull();
  });

  it("says how many versions the cloud listing has seen (#930)", () => {
    const { rerender } = render(<ScanStatus t={t} runtime={{
      scanning: true, scan_progress: progress({ step: "cloud", done: 94000, total: 142000, percent: 84 }),
    }} />);
    expect(screen.getByTestId("scan-step")).toHaveTextContent("vault.scan.cloud_detail");
    // More than the catalog knew: the total no longer says anything.
    rerender(<ScanStatus t={t} runtime={{
      scanning: true, scan_progress: progress({ step: "cloud", done: 143000, total: 142000, percent: 92 }),
    }} />);
    expect(screen.getByTestId("scan-step")).toHaveTextContent(`vault.scan.cloud_seen ${JSON.stringify({ done: formatNumber(143000) })}`);
  });

  it("invents no percentage in a first scan (#930)", () => {
    render(<ScanStatus t={t} runtime={{ scanning: true, scan_progress: progress({ done: 31200 }) }} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).not.toHaveAttribute("aria-valuenow");
    expect(within(bar).getByTestId("scan-bar-indeterminate")).toBeInTheDocument();
    expect(screen.queryByTestId("scan-percent")).toBeNull();
    expect(screen.queryByTestId("scan-remaining")).toBeNull();
    expect(screen.getByTestId("scan-step")).toHaveTextContent(`vault.scan.traversal_seen ${JSON.stringify({ done: formatNumber(31200) })}`);
  });

  it("never reads 100% while the scan runs (#930)", () => {
    render(<ScanStatus t={t} runtime={{ scanning: true, scan_progress: progress({ step: "closing", percent: 99.9 }) }} />);
    expect(screen.getByTestId("scan-percent")).toHaveTextContent("99%");
    expect(screen.getByTestId("scan-step").textContent).toBe("vault.scan.now_closing");
  });

  it("counts files and bytes of the fingerprints, and leaves their time to the expected finish (#755)", () => {
    render(<ScanStatus t={t} runtime={{
      scanning: true, scan_progress: progress({ step: "verification", done: 1200, total: 138822, percent: 40 }),
      verify_files_total: 138822, verify_files_done: 1200,
      verify_bytes_total: 2 * 1024 ** 3, verify_bytes_done: 1024 ** 3,
    }} />);
    const line = screen.getByTestId("scan-step").textContent ?? "";
    expect(line).toContain("vault.scan.now_verification · vault.scan.verification_detail ");
    expect(line).toContain("1.0 GiB");
    expect(line).toContain("2.0 GiB");
    expect(screen.queryByTestId("scan-remaining")).toBeNull();
    expect(screen.queryByTestId("scan-last-failed")).toBeNull();
  });

  it("presents an older source error below the running scan, with its cause translated", () => {
    render(<ScanStatus t={t} runtime={{
      scanning: true,
      last_error_source: "Source scan blocked: Visited directory changed during traversal: a/b",
      last_error_source_at: "2026-11-15T12:58:00+00:00",
      last_error_source_cause: "tree_changed",
    }} />);
    const status = screen.getByTestId("scan-status");
    const failed = screen.getByTestId("scan-last-failed");
    // Below the running scan, muted, and saying the scan resolves it.
    expect(status.lastElementChild).toBe(failed);
    expect(failed).toHaveClass("text-muted");
    expect(failed.textContent).toContain("vault.scan.previous_failed");
    expect(failed.textContent).toContain("vault.scan.cause.tree_changed");
    expect(failed.textContent).not.toContain("Visited directory changed");
    expect(failed.textContent).not.toContain("2026-11-15T12:58");
    expect(failed.textContent).toContain("vault.scan.previous_failed_resolving");
    expect(screen.getByTestId("scan-after").textContent).toBe("vault.scan.after_resolves");
  });

  it("keeps the stored text of an unknown cause", () => {
    render(<ScanStatus t={t} runtime={{
      scanning: false, last_error_source: "Source scan: boom", last_error_source_at: "2026-11-15T12:58:00+00:00",
      last_error_source_cause: null,
    }} />);
    const failed = screen.getByTestId("scan-last-failed");
    expect(failed.textContent).toContain("Source scan: boom");
    expect(failed).toHaveClass("text-ink");
    expect(failed.textContent).not.toContain("previous_failed_resolving");
    expect(screen.queryByTestId("scan-in-progress")).toBeNull();
  });

  it("shows how much of an unconfirmed Vault is already in the cloud (#711)", () => {
    render(<ScanStatus t={t} unconfirmed adoption={{ inCloud: 80000, total: 139256 }} runtime={{
      scanning: true,
    }} />);
    const adoption = screen.getByTestId("adoption-progress");
    expect(adoption.textContent).toContain("vault.adoption.in_cloud");
    expect(within(adoption).getByRole("progressbar").getAttribute("aria-valuenow")).toMatch(/^57\.4/);
    expect(screen.getByTestId("scan-after").textContent).toBe("vault.scan.after_confirms");
  });
});
