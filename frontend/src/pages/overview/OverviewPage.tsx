import { useMemo, useState, type ReactNode } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Archive, CircleAlert, Clock, Coins, Hourglass, Plus, ShieldCheck } from "lucide-react";

import { apiQueryKeys, fetchBillingExport, fetchGeneralVaults, statsRefreshMs, vaultApi, type GeneralVault, type GeneralOverview, type ScanProgress, type StatsResponse, type VaultCreationCancelled, type VaultListItem } from "@/api";
import { MoreDetails } from "@/components/MoreDetails";
import { ProblemCount } from "@/components/ProblemCount";
import { VaultStateBadge } from "@/components/VaultStateBadge";
import { vaultState } from "@/lib/vaultState";
import { ScanBar } from "@/components/ScanBar";
import { StopProtectionDialog } from "@/components/StopProtectionDialog";
import { VaultDeletionDialog } from "@/components/VaultDeletionDialog";
import { VaultCreationCancel } from "@/components/VaultCreationCancel";
import { buttonVariants } from "@/components/ui/button";
import { useI18n } from "@/i18n";
import { errorMessage } from "@/lib/errorMessage";
import { cancelledMessage, minutesLeft } from "@/lib/vaultBucket";
import { scanPercent } from "@/lib/scanProgress";
import { cn } from "@/lib/utils";
import { formatBytes, formatMonth } from "@/lib/format";
import { useMoney } from "@/money";
import { vaultFilesUrl } from "@/router";

const STATS_REFRESH_MS = 60_000;
/** Keeps «2026-12» on one line in a narrow tile. */
const NON_BREAKING_HYPHEN = "\u2011";
/**
 * Tighter columns until the table has room for all seven at ease. System fonts
 * differ in width: the widest common one (DejaVu Sans) must still fit.
 */
const cellPadding = "px-1.5 first:pl-3 last:pr-3 @min-[54rem]:px-3";
type SortKey = "name" | "state" | "protected" | "local" | "cloud" | "cost" | "problems";
/** Worst first, so an ascending sort puts the Vaults that need attention on top. */
const STATE_RANK: Record<string, number> = { problem: 1, unconfirmed: 2, pending: 3, stopped: 4, cloud_only: 5, protected: 6, unsupported: 7, excluded: 8, empty: 9, unknown: 10 };

type Row = {
  id: number; name: string; state: string; protected: number; files: number; local: number; cloud: number;
  cost: number | null; problems: number; loaded: boolean; manual: boolean; pending: number;
  /** In the cloud and verified, waiting for a scan to confirm the Local Copy (#711). */
  awaiting: number;
  /** The bar of the running scan, null when none runs (#930). */
  scan: ScanProgress | null;
};

function rowFor(vault: VaultListItem, stats: StatsResponse | undefined, overview: GeneralOverview | undefined): Row {
  const states = (stats?.states ?? {}) as Record<string, number>;
  // Unconfirmed hides the state underneath; the last known one still tells
  // what waits for upload and what is already in the cloud (#711).
  const known = (stats?.last_known_states ?? states) as Record<string, number>;
  const unconfirmed = (states.unconfirmed ?? 0) > 0;
  const storage = (stats?.storage ?? {}) as { local_bytes?: number; cloud_bytes?: number };
  const summary = overview?.vaults?.find((item) => item.id === vault.id);
  const state = vaultState(stats);
  return {
    id: vault.id, name: vault.name, state, loaded: Boolean(stats), manual: Boolean(stats?.manual_upload),
    pending: (unconfirmed ? known.pending : states.pending) ?? 0,
    protected: states.protected ?? 0,
    awaiting: unconfirmed ? Math.max(0, (known.protected ?? 0) - (states.protected ?? 0)) : 0,
    files: Object.entries(states).filter(([name]) => name !== "excluded" && name !== "unsupported").reduce((sum, [, count]) => sum + count, 0),
    local: storage.local_bytes ?? 0, cloud: storage.cloud_bytes ?? 0,
    cost: summary ? summary.monthly_estimate : null, problems: summary?.open_problem_count ?? 0,
    scan: stats?.runtime?.scan_progress ?? null,
  };
}

function Tile({ icon, label, value, detail, tone = "neutral", testId }: {
  icon: ReactNode; label: string; value: ReactNode; detail?: ReactNode; tone?: "neutral" | "good" | "warn" | "bad"; testId?: string;
}) {
  const accent = { neutral: "text-muted", good: "text-green", warn: "text-[var(--state-restoring-fg)]", bad: "text-destructive" }[tone];
  return <div className="grid min-w-0 content-start gap-1 rounded-card border border-line bg-surface p-3 sm:p-4" data-testid={testId} data-tone={tone}>
    <p className="flex items-center gap-2 text-xs font-semibold text-muted sm:text-sm"><span className={accent}>{icon}</span>{label}</p>
    <p className="text-xl font-extrabold tabular-nums sm:text-2xl">{value}</p>
    {detail ? <div className="text-xs text-muted sm:text-sm">{detail}</div> : null}
  </div>;
}

/**
 * The protected share and, lighter, the share already in the cloud that a
 * scan has still to confirm (#711). Decorative: the numbers beside it say it.
 */
function ProtectionBar({ protectedCount, awaiting, total, className }: {
  protectedCount: number; awaiting: number; total: number; className?: string;
}) {
  const share = (count: number) => `${Math.max(0, Math.min(100, (count / total) * 100))}%`;
  return <span aria-hidden="true" data-testid="protection-bar"
    className={cn("flex h-1.5 w-full overflow-hidden rounded-badge bg-[var(--progress-track)]", className)}>
    <span className="block h-full bg-green" style={{ width: share(protectedCount) }} />
    <span className="block h-full bg-green/40" style={{ width: share(awaiting) }} />
  </span>;
}

/** Home: how protected is everything, and which Vault needs attention. */
export function OverviewPage({ vaults, overview }: { vaults: VaultListItem[]; overview?: GeneralOverview }) {
  const { t, locale } = useI18n();
  const [sort, setSort] = useState<{ key: SortKey; ascending: boolean }>({ key: "state", ascending: true });
  const [stopped, setStopped] = useState<GeneralVault | null>(null);
  const [deleting, setDeleting] = useState<GeneralVault | null>(null);
  const general = useQuery({ queryKey: apiQueryKeys.generalVaults, queryFn: fetchGeneralVaults, refetchInterval: STATS_REFRESH_MS });
  // What AWS billed for the Vault Buckets in the newest month, when the
  // billing export is read (#738): never the whole AWS bill. Its setup steps
  // live on the System page only.
  const billing = useQuery({ queryKey: apiQueryKeys.billingExport, queryFn: fetchBillingExport, retry: false });
  const billed = billing.data?.state === "ok" ? billing.data.periods[0] : undefined;
  const queryClient = useQueryClient();
  const [retrying, setRetrying] = useState<number | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [cancelledCreation, setCancelledCreation] = useState<VaultCreationCancelled | null>(null);
  const stats = useQueries({ queries: vaults.map((vault) => ({
    queryKey: apiQueryKeys.vaultStats(vault.id),
    queryFn: () => vaultApi(vault.id).stats(),
    refetchInterval: (query: { state: { data?: StatsResponse } }) => statsRefreshMs(query.state.data),
  })) });
  const number = useMemo(() => new Intl.NumberFormat(locale), [locale]);
  const { money: shown, total, note } = useMoney(locale);
  const money = (value: number | null | undefined, signed = false) => shown(value, { currency: overview?.currency, signed });
  const rows = vaults.map((vault, index) => rowFor(vault, stats[index]?.data, overview));
  const sorted = [...rows].sort((a, b) => {
    const value = (row: Row) => sort.key === "name" ? row.name.toLocaleLowerCase() : sort.key === "state" ? STATE_RANK[row.state] ?? 10 : row[sort.key] ?? -1;
    const [left, right] = [value(a), value(b)];
    const order = left < right ? -1 : left > right ? 1 : a.name.localeCompare(b.name);
    return sort.ascending ? order : -order;
  });
  // What the estimate counts besides the listed Vaults; a part with nothing in
  // the cloud is not shown. The total is the sum of the rows as they read, so
  // it always matches them (#915).
  const extras = [
    { key: "archived", label: t("overview.archived", { count: overview?.archived_vaults?.count ?? 0 }), part: overview?.archived_vaults },
    { key: "backups", label: t("overview.backups_row"), part: overview?.metadata_backups },
  ].flatMap(({ part, ...extra }) => part && part.bytes > 0 ? [{ ...extra, bytes: part.bytes, cost: part.monthly_estimate }] : []);
  const estimated = overview ? total([...rows.map((row) => row.cost ?? 0), ...extras.map((extra) => extra.cost)], overview.currency) : "—";
  const totals = rows.reduce((sum, row) => ({
    protected: sum.protected + row.protected, files: sum.files + row.files, awaiting: sum.awaiting + row.awaiting,
  }), { protected: 0, files: 0, awaiting: 0 });
  const pending = rows.reduce((sum, row) => sum + row.pending, 0);
  // Manual Upload Vaults wait for the Owner, not for automatic upload (#647).
  const manualPending = rows.reduce((sum, row) => sum + (row.manual ? row.pending : 0), 0);
  // Stopped Uploads wait for the Owner, not for the queue (#630): counted apart.
  const stoppedFiles = stats.reduce((sum, query) => sum + Number((query.data?.states as Record<string, number> | undefined)?.stopped ?? 0), 0);
  const loaded = stats.length > 0 && stats.every((query) => query.data || query.error);
  const archived = (general.data?.items ?? []).filter((vault) => vault.lifecycle === "stopping" || vault.lifecycle === "tombstone");
  // New Vaults whose own bucket is not created and verified yet (#735).
  const creating = (general.data?.items ?? []).filter((vault) => vault.lifecycle === "provisioning");
  async function retryBucket(vaultId: number) {
    setRetrying(vaultId);
    setRetryError(null);
    try {
      const state = await vaultApi(vaultId).retryBucket();
      // A Vault that became active joins the Vault list.
      if (state.state === "ready") await queryClient.invalidateQueries();
      else await general.refetch();
    } catch (err) {
      setRetryError(errorMessage(err, t));
    } finally {
      setRetrying(null);
    }
  }
  const archivedOpen = typeof window !== "undefined" && window.location.hash === "#archived" ? true : undefined;
  const problems = overview?.open_problem_count;
  // The tile takes its tone from the protected share, never green at 0 of N (#658).
  const protectedTone = !loaded || totals.files === 0 ? "neutral" : totals.protected >= totals.files ? "good" : "warn";
  const columns: { key: SortKey; label: string; numeric?: boolean; nowrap?: boolean }[] = [
    { key: "name", label: t("overview.col_vault") }, { key: "state", label: t("overview.col_state") },
    { key: "protected", label: t("overview.col_files"), numeric: true }, { key: "local", label: t("overview.col_local"), numeric: true, nowrap: true },
    { key: "cloud", label: t("overview.col_cloud"), numeric: true, nowrap: true }, { key: "cost", label: t("overview.col_cost"), numeric: true, nowrap: true },
    { key: "problems", label: t("overview.col_problems"), numeric: true },
  ];
  // The pause action lives on the Vault page (#647); here only its badge.
  const paused = (row: Row) => general.data?.items.find((item) => item.id === row.id)?.paused
    ? <span className="w-fit rounded-full border border-line px-2 py-1 text-xs font-bold" title={t("vault_pause.help")} data-testid="overview-paused">{t("vault_pause.paused")}</span> : null;
  const scan = (row: Row) => {
    if (!row.scan) return null;
    const percent = scanPercent(row.scan);
    return <span className="mt-1.5 grid max-w-48 gap-0.5" data-testid="overview-scan">
      <ScanBar thin progress={row.scan} label={t("overview.scan_of", { name: row.name })} t={t} />
      <span className="text-xs font-normal text-muted">{percent === null ? t("vault.scan.panel_title") : t("overview.scan_percent", { percent })}</span>
    </span>;
  };
  const cell = (row: Row, key: SortKey): ReactNode => {
    if (key === "name") return <><a href={vaultFilesUrl(row.id)} className="font-bold text-ink no-underline hover:underline">{row.name}</a>{scan(row)}</>;
    if (key === "state") return <div className="grid justify-items-start gap-2"><VaultStateBadge state={row.state} manual={row.manual} t={t} />{paused(row)}</div>;
    if (!row.loaded && key !== "cost" && key !== "problems") return <span className="text-muted">—</span>;
    if (key === "protected") return <span className="grid justify-items-end gap-1">
      <span className="whitespace-nowrap">{number.format(row.protected)} / {number.format(row.files)}</span>
      {row.awaiting > 0 && <span className="text-xs text-muted" data-testid="overview-awaiting">{t("overview.row_awaiting", { count: number.format(row.awaiting) })}</span>}
      {row.files > 0 && <ProtectionBar protectedCount={row.protected} awaiting={row.awaiting} total={row.files} className="w-24" />}
    </span>;
    if (key === "local") return formatBytes(row.local);
    if (key === "cloud") return formatBytes(row.cloud);
    if (key === "cost") return row.cost === null ? "—" : money(row.cost);
    return row.problems ? <ProblemCount count={row.problems}>{number.format(row.problems)}</ProblemCount> : <span className="text-muted">0</span>;
  };

  return <div className="grid min-w-0 gap-6" data-testid="overview">
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0"><h1 className="text-2xl font-bold">{t("nav.overview")}</h1><p className="text-sm text-muted">{t("overview.subtitle")}</p></div>
      <a href="/vaults/new" className={buttonVariants({ variant: "primary", className: "no-underline" })}><Plus aria-hidden="true" />{t("nav.new_vault")}</a>
    </div>

    {vaults.length === 0 ? <section className="grid justify-items-start gap-3 rounded-panel border border-dashed border-line bg-surface p-6">
      <h2 className="text-lg font-bold">{t("overview.no_vaults_title")}</h2><p className="text-muted">{t("overview.no_vaults_body")}</p>
      <a href="/vaults/new" className={buttonVariants({ variant: "primary", className: "no-underline" })}><Plus aria-hidden="true" />{t("nav.new_vault")}</a>
    </section> : <>
      <section className="grid grid-cols-2 gap-2 sm:gap-3 xl:grid-cols-4" aria-label={t("overview.summary")}>
        <Tile testId="tile-protected" icon={<ShieldCheck className="size-4" />} tone={protectedTone} label={t("overview.tile_protected")}
          value={loaded ? number.format(totals.protected) : "—"} detail={loaded ? <>{t("overview.tile_protected_of", { total: number.format(totals.files) })}
            {totals.awaiting > 0 && <span className="block" data-testid="tile-protected-awaiting">{t("overview.tile_protected_awaiting", { count: totals.awaiting })}</span>}
            {totals.files > 0 && <ProtectionBar protectedCount={totals.protected} awaiting={totals.awaiting} total={totals.files} className="mt-2" />}</> : null} />
        <Tile testId="tile-pending" icon={<Clock className="size-4" />} tone={pending ? "warn" : "neutral"} label={t("overview.tile_pending")}
          value={loaded ? number.format(pending) : "—"} detail={<>{(!loaded || manualPending < pending || pending === 0) && t("overview.tile_pending_hint")}
            {loaded && manualPending > 0 && <span className="block" data-testid="tile-pending-manual">{t("overview.tile_pending_manual", { count: manualPending })}</span>}{loaded && stoppedFiles > 0 && <span className="block" data-testid="tile-stopped">{t("overview.tile_stopped", { count: stoppedFiles })}</span>}</>} />
        <Tile testId="tile-problems" icon={<CircleAlert className="size-4" />} tone={problems ? "bad" : "neutral"} label={t("overview.tile_problems")}
          value={problems === undefined ? "—" : number.format(problems)}
          detail={problems ? <a href="/problems" className="font-semibold text-ink underline">{t("overview.tile_problems_link")}</a> : t("overview.tile_problems_none")} />
        <Tile testId="tile-cost" icon={<Coins className="size-4" />} label={t("overview.tile_cost", { month: overview?.month?.replace("-", NON_BREAKING_HYPHEN) ?? "—" })}
          value={estimated}
          detail={<>{overview ? <span title={t("essential.estimate_note")}>{overview.previous_month_delta == null ? t("essential.no_comparison")
            : t("essential.month_delta", { cost: money(overview.previous_month_delta, true) })}</span> : null}
          {billed && <span className="block" data-testid="tile-cost-billed">{t("billed_cost.overview_billed", { month: formatMonth(billed.period, locale), cost: shown(billed.vaults_total, { currency: billing.data?.currency }) })}</span>}</>} />
      </section>

      <section className="grid min-w-0 gap-2" aria-labelledby="overview-vaults">
        <h2 id="overview-vaults" className="text-lg font-bold">{t("nav.vaults")}</h2>
        {/* Table or cards by the width left to the page, not by the screen. */}
        <div className="@container min-w-0">
        <div className="hidden overflow-x-auto rounded-card border border-line bg-surface @min-[43rem]:block">
          <table className="w-full text-[13px] @min-[54rem]:text-sm" data-testid="overview-table">
            <thead className="border-b border-line bg-canvas/60 text-left text-[11px] text-muted uppercase @min-[54rem]:text-xs"><tr>{columns.map((column) => {
              const active = sort.key === column.key;
              return <th key={column.key} scope="col" aria-sort={active ? (sort.ascending ? "ascending" : "descending") : "none"} className={cn(cellPadding, "py-2 font-bold @min-[54rem]:whitespace-nowrap", column.numeric && "text-right")}>
                <button type="button" className={cn("inline-flex min-h-9 items-center gap-1 text-left uppercase", column.numeric && "flex-row-reverse text-right")} aria-label={t("overview.sort_by", { column: column.label })}
                  onClick={() => setSort({ key: column.key, ascending: active ? !sort.ascending : true })}>
                  {column.label}{active ? (sort.ascending ? <ArrowUp className="size-3" aria-hidden="true" /> : <ArrowDown className="size-3" aria-hidden="true" />) : null}
                </button></th>;
            })}</tr></thead>
            <tbody>{sorted.map((row) => <tr key={row.id} className="border-t border-line first:border-t-0 hover:bg-green-soft/40" data-testid="overview-row">
              {columns.map((column) => <td key={column.key} className={cn(cellPadding, "py-2.5", column.numeric && "text-right tabular-nums", column.nowrap && "whitespace-nowrap")}>{cell(row, column.key)}</td>)}
            </tr>)}</tbody>
            {extras.length > 0 && <tfoot className="border-t border-line">
              {extras.map((extra) => <tr key={extra.key} className="border-t border-line text-muted first:border-t-0" data-testid={`overview-extra-${extra.key}`}>
                <th scope="row" colSpan={3} className={cn(cellPadding, "py-2.5 text-left font-normal")}>{extra.label}</th>
                <td colSpan={2} className={cn(cellPadding, "py-2.5 text-right whitespace-nowrap tabular-nums")}>{formatBytes(extra.bytes)}</td>
                <td className={cn(cellPadding, "py-2.5 text-right whitespace-nowrap tabular-nums")}>{money(extra.cost)}</td><td />
              </tr>)}
              <tr className="border-t border-line font-bold" data-testid="overview-cost-total">
                <th scope="row" colSpan={5} className={cn(cellPadding, "py-2.5 text-left")}>{t("overview.cost_total")}</th>
                <td className={cn(cellPadding, "py-2.5 text-right whitespace-nowrap tabular-nums")}>{estimated}</td><td />
              </tr>
            </tfoot>}
          </table>
        </div>
        <ul className="grid gap-2 @min-[43rem]:hidden" data-testid="overview-cards">{sorted.map((row) => <li key={row.id}>
          <a href={vaultFilesUrl(row.id)} className="grid min-w-0 gap-2 rounded-card border border-line bg-surface p-3 text-ink no-underline">
            <span className="flex min-w-0 items-start justify-between gap-2"><span className="min-w-0 flex-1 font-bold break-words">{row.name}{scan(row)}</span><span className="grid justify-items-end gap-1"><VaultStateBadge state={row.state} manual={row.manual} t={t} />{paused(row)}</span></span>
            <span className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
              <span className="text-muted">{t("overview.col_files")}</span><span className="text-right tabular-nums">{cell(row, "protected")}</span>
              <span className="text-muted">{t("overview.col_local")}</span><span className="text-right tabular-nums">{cell(row, "local")}</span>
              <span className="text-muted">{t("overview.col_cloud")}</span><span className="text-right tabular-nums">{cell(row, "cloud")}</span>
              <span className="text-muted">{t("overview.col_cost")}</span><span className="text-right tabular-nums">{cell(row, "cost")}</span>
              {row.problems ? <><span className="text-muted">{t("overview.col_problems")}</span><span className="justify-self-end">{cell(row, "problems")}</span></> : null}
            </span>
          </a></li>)}
          {extras.length > 0 && <li className="grid min-w-0 gap-1 rounded-card border border-line bg-surface p-3 text-sm" data-testid="overview-cost-card">
            {extras.map((extra) => <span key={extra.key} className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 text-muted">{extra.label} · {formatBytes(extra.bytes)}</span><span className="whitespace-nowrap tabular-nums">{money(extra.cost)}</span></span>)}
            <span className="flex items-baseline justify-between gap-3 border-t border-line pt-1 font-bold"><span>{t("overview.cost_total")}</span><span className="whitespace-nowrap tabular-nums">{estimated}</span></span>
          </li>}</ul>
        </div>
        <div><p className="text-xs text-muted">{t("essential.estimate_note")}</p>
          <MoreDetails label={t("ui.more_details")} className="text-xs">{[note(t), t("overview.cost_note.details")].join("\n")}</MoreDetails></div>
      </section>
    </>}

    {cancelledCreation ? <p className="rounded-card border border-line bg-surface p-3 text-sm break-words" role="status" data-testid="overview-creation-cancelled">
      {cancelledMessage(cancelledCreation, t)}</p> : null}

    {/* A Vault Bucket Problem links here (#735): it opens on #creating. */}
    {creating.length > 0 && <details id="creating" open className="rounded-card border border-line bg-surface p-3" data-testid="overview-creating">
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 font-semibold"><Hourglass className="size-4 text-muted" aria-hidden="true" />{t("overview.creating", { count: creating.length })}</summary>
      <p className="mb-2 text-sm text-muted">{t("overview.creating_help")}</p>
      {retryError ? <p className="mb-2 rounded-[10px] bg-red-soft px-3.5 py-3 text-sm text-ink" role="alert">{retryError}</p> : null}
      <ul className="grid">{creating.map((vault) => {
        const bucket = vault.bucket_provisioning;
        const failed = bucket?.state === "failed";
        const settling = bucket?.state === "settling";
        const badge = failed ? t("overview.creating_failed")
          : settling ? t("overview.creating_settling", { count: minutesLeft(bucket) })
            : t("overview.creating_pending");
        return <li key={vault.id} className="grid min-w-0 gap-1 border-t border-line py-2" data-testid="overview-creating-vault">
          <span className="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <span className="flex min-w-0 flex-wrap items-center gap-2"><span className="min-w-0 break-words">{vault.name}</span>
              <span className={cn("w-fit rounded-full border px-2 py-1 text-xs font-bold", failed ? "border-destructive text-destructive" : "border-line")}>
                {badge}</span></span>
            <span className="flex flex-wrap items-center gap-2">
              {!settling ? <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={retrying !== null}
                onClick={() => void retryBucket(vault.id)}>{t("ui.vault_create.bucket_retry")}</button> : null}
              <VaultCreationCancel vaultId={vault.id} vaultName={vault.name} bucket={bucket?.bucket ?? vault.s3_bucket ?? ""} size="sm"
                disabled={retrying !== null} onCancelled={(outcome) => { setCancelledCreation(outcome); void general.refetch(); }} />
            </span>
          </span>
          {bucket && failed ? <span className="text-sm break-words text-muted">{t("ui.vault_create.bucket_failed", { bucket: bucket.bucket, error: bucket.error ?? "" })}</span> : null}
        </li>;
      })}</ul>
    </details>}

    {/* A Vault Deletion Problem links here (#717): it opens on #archived. */}
    {archived.length > 0 && <details id="archived" open={archivedOpen} className="rounded-card border border-line bg-surface p-3" data-testid="overview-archived">
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 font-semibold"><Archive className="size-4 text-muted" aria-hidden="true" />{t("overview.archived", { count: archived.length })}</summary>
      <p className="mb-2 text-sm text-muted">{t("overview.archived_help")}</p>
      <ul className="grid">{archived.map((vault) => <li key={vault.id} className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-t border-line py-2">
        <span className="flex min-w-0 flex-wrap items-center gap-2"><span className="min-w-0 break-words">{vault.name}</span>
          {vault.vault_deletion_status ? <span className={cn("w-fit rounded-full border px-2 py-1 text-xs font-bold", vault.vault_deletion_status === "failed" ? "border-destructive text-destructive" : "border-line")}
            data-testid="overview-vault-deletion">{t(`vault_deletion.badge_${vault.vault_deletion_status}`)}</span> : null}</span>
        <span className="flex flex-wrap gap-2">
          <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} onClick={() => setStopped(vault)}>{t("stop_protection.status")}</button>
          {vault.lifecycle === "tombstone" ? <button type="button" className={buttonVariants({ variant: vault.vault_deletion_status ? "secondary" : "danger", size: "sm" })}
            onClick={() => setDeleting(vault)}>{vault.vault_deletion_status ? t("vault_deletion.title") : t("vault_deletion.action")}</button> : null}
        </span>
      </li>)}</ul>
    </details>}
    <VaultDeletionDialog open={deleting !== null} onOpenChange={(open) => { if (!open) setDeleting(null); }} vaultId={deleting?.id ?? 0} vaultName={deleting?.name ?? ""} onCompleted={async () => { await general.refetch(); }} />
    <StopProtectionDialog open={stopped !== null} onOpenChange={(open) => { if (!open) setStopped(null); }} vaultId={stopped?.id ?? 0} vaultName={stopped?.name ?? ""} onCompleted={async () => { await general.refetch(); }} />
  </div>;
}
