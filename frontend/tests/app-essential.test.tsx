import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { configureApiClient, resetApiClientForTests } from "@/api";
import App from "@/App";
import { I18nProvider } from "@/i18n/I18nProvider";
import { defaultVersion, defaultDisplayCurrency, defaultBillingExport, defaultCloudUsage, defaultDuplicateCleanup, defaultMirrorCleanup, defaultMinimumStorage, defaultVaultBilledCost, loadCatalog } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

const vaults = [{ id: 1, uuid: "first", name: "First" }, { id: 2, uuid: "second", name: "Second" }];
const location = () => `${window.location.pathname}${window.location.search}`;

describe("Owner app routing and shell (#512)", () => {
  const calls: string[] = [];
  let blocked = false;
  let reloads = 0;
  let stopped = 0;
  let adopting = false;
  beforeEach(() => {
    blocked = false; reloads = 0; stopped = 0; adopting = false;
    calls.length = 0; localStorage.clear(); resetApiClientForTests(); window.history.replaceState({}, "", "/");
    window.addEventListener("beforeunload", () => { reloads += 1; });
    configureApiClient({ fetch: vi.fn(async (input) => {
      const url = String(input); calls.push(url);
      if (url.startsWith("/api/me")) return jsonResponse({ id: 1, display_name: "Owner", csrf_token: "csrf", auth_method: "local", locale: "en", locales: ["en","it"], stopped_vault: null });
      if (/^\/api\/vaults\/\d+\/duplicate-cleanup/.test(url)) return jsonResponse(defaultDuplicateCleanup);
      if (/^\/api\/vaults\/\d+\/mirror-cleanup/.test(url)) return jsonResponse(defaultMirrorCleanup);
      if (/^\/api\/vaults\/\d+\/minimum-storage/.test(url)) return jsonResponse(defaultMinimumStorage);
      if (/^\/api\/vaults\/\d+\/cloud-usage/.test(url)) return jsonResponse(defaultCloudUsage);
      if (/^\/api\/vaults\/\d+\/billed-cost/.test(url)) return jsonResponse(defaultVaultBilledCost);
      if (url.startsWith("/api/billing-export")) return jsonResponse(defaultBillingExport);
      if (url.startsWith("/api/version")) return jsonResponse(defaultVersion);
      if (url.startsWith("/api/display-currency")) return jsonResponse(defaultDisplayCurrency);
      if (/^\/api\/vaults\/\d+\/stats$/.test(url)) {
        const second = url.startsWith("/api/vaults/2/");
        if (adopting && !second) return jsonResponse({ states: { unconfirmed: 10, excluded: 1 }, protection_state: "unconfirmed", storage: { local_bytes: 2048, cloud_bytes: 1024 }, active_jobs: 0, last_known_states: { protected: 6, pending: 4, excluded: 1 }, runtime: {}, source_volume: {}, delete_enabled: true });
        return jsonResponse({ states: second ? { protected: 5, ...(stopped ? { stopped } : {}) } : { protected: 3, pending: 2 }, protection_state: second ? (stopped ? "stopped" : "protected") : "pending", protection_suspended: false, storage: { local_bytes: 2048, cloud_bytes: 1024 }, active_jobs: 0, last_known_states: {}, runtime: {}, source_volume: {}, delete_enabled: true });
      }
      if (/^\/api\/(vaults\/\d+\/)?files/.test(url)) return jsonResponse({ items: [{ type: "file", name: "first.jpg", path: "first.jpg", state: "protected" }], total: 1 });
      if (url.startsWith("/api/vaults")) return jsonResponse({ items: vaults });
      if (url.startsWith("/api/i18n/catalog")) return jsonResponse({ locale: "en", locales: ["en","it"], messages: loadCatalog() });
      if (url.startsWith("/api/upload-activity")) {
        const idle = { files: 0, bytes: 0, transferred_bytes: 0 };
        return jsonResponse({ observed_at: "2026-11-06T10:00:00Z", global: { stability_wait: idle, queued: idle, uploading: { files: 13, bytes: 1000, transferred_bytes: 250 }, verifying: idle, awaiting_admission_files: 0, next_stable_at: null }, vaults: [] });
      }
      if (url.startsWith("/api/problems") || url.startsWith("/api/general/vaults") || url.startsWith("/api/general/source-volumes")) return jsonResponse({ items: [] });
      if (url.startsWith("/api/general")) return jsonResponse({ vaults: [{ id: 1, uuid: "first", name: "First", lifecycle: "active", monthly_estimate: 0.5, open_problem_count: 1 }, { id: 2, uuid: "second", name: "Second", lifecycle: "active", monthly_estimate: 0.25, open_problem_count: 0 }], open_problem_count: 1, month: "2026-11", monthly_estimate: 0.75, previous_month_delta: null, currency: "EUR", email_configured: false, last_verified_backup: null, cloud_preflight: blocked ? { status: "blocked", remediation: "Grant s3:GetBucketPublicAccessBlock", next_probe_at: null } : undefined });
      if (url.startsWith("/api/notifications")) return jsonResponse({ items: [], unread_count: 0 });
      return jsonResponse({});
    }) });
  });
  afterEach(() => { vi.unstubAllGlobals(); resetApiClientForTests(); });
  function show() { renderWithQueryClient(<I18nProvider><App /></I18nProvider>); }

  it.each(["/", "/system", "/problems", "/vaults/new", "/vaults/1/files", "/vaults/1/settings"])("shows upload activity in the header on %s", async (path) => {
    window.history.replaceState({}, "", path); show();
    const indicator = await screen.findByTestId("upload-indicator");
    expect(within(screen.getByRole("banner")).getByTestId("upload-indicator")).toBe(indicator);
    expect(indicator).toHaveAccessibleName(/^13 files/);
  });

  it("opens on the Overview: one row per Vault, totals and no file browser", async () => {
    show();
    expect(await screen.findByRole("heading", { level: 1, name: "Overview" })).toBeInTheDocument();
    const table = screen.getByTestId("overview-table");
    await waitFor(() => expect(within(table).getAllByTestId("overview-row")).toHaveLength(2));
    expect(await within(screen.getByTestId("tile-protected")).findByText("8")).toBeInTheDocument();
    expect(within(screen.getByTestId("tile-pending")).getByText("2")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "First" })).toHaveAttribute("href", "/vaults/1/files");
    expect(screen.queryByTestId("file-browser")).not.toBeInTheDocument();
  });

  it("counts Stopped Uploads apart from pending, so they do not read as a stall (#630)", async () => {
    stopped = 4; show();
    const tile = await screen.findByTestId("tile-pending");
    expect(await within(tile).findByTestId("tile-stopped")).toHaveTextContent(/^4 stopped by you/);
    expect(within(tile).getByText("2")).toBeInTheDocument();
    const table = screen.getByTestId("overview-table");
    await waitFor(() => expect(within(table).getAllByTestId("overview-row")[1]).toHaveTextContent("5 / 9"));
    expect(within(table).getByText("Stopped by you")).toHaveAttribute("data-state", "stopped");
  });

  it("tells what an unconfirmed Vault already has in the cloud and still waits for (#711)", async () => {
    adopting = true; show();
    const tile = await screen.findByTestId("tile-protected");
    expect(await within(tile).findByTestId("tile-protected-awaiting")).toHaveTextContent("6 files in the cloud, awaiting scan confirmation");
    expect(within(tile).getByText("5")).toBeInTheDocument(); // only the confirmed ones count as protected
    expect(within(screen.getByTestId("tile-pending")).getByText("4")).toBeInTheDocument();
    const table = screen.getByTestId("overview-table");
    expect(await within(table).findByTestId("overview-awaiting")).toHaveTextContent("+6 in the cloud, to confirm");
    expect(within(table).getAllByTestId("protection-bar").length).toBe(2);
  });

  it("lists the Vaults in the header switcher, not in the sidebar", async () => {
    show();
    const navigation = await screen.findByRole("navigation", { name: "Main navigation" });
    expect(within(navigation).queryByText("Second")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("vault-switcher"));
    await userEvent.setup().click(await screen.findByRole("button", { name: "Second" }));
    expect(location()).toBe("/vaults/2/files");
    expect(await screen.findByRole("heading", { level: 1, name: "Second" })).toBeInTheDocument();
  });

  it.each([
    ["/?vault_id=2&directory=a&file=a%2Fb.jpg", "/vaults/2/files?directory=a&file=a%2Fb.jpg"],
    ["/?vault_id=1&settings=1", "/vaults/1/settings"],
    ["/general", "/system"],
  ])("redirects the legacy address %s", async (legacy, current) => {
    window.history.replaceState({}, "", legacy); show();
    await waitFor(() => expect(location()).toBe(current));
  });

  it("navigates between sections without reloading the document", async () => {
    show(); await screen.findByRole("heading", { level: 1, name: "Overview" });
    const user = userEvent.setup();
    const navigation = screen.getByRole("navigation", { name: "Main navigation" });
    await user.click(await within(navigation).findByRole("link", { name: "Problems: 1 open" }));
    expect(location()).toBe("/problems");
    expect(await screen.findByRole("heading", { level: 1, name: "Problems" })).toBeInTheDocument();
    await user.click(within(navigation).getByRole("link", { name: "System" }));
    expect(await screen.findByRole("heading", { level: 1, name: "System" })).toBeInTheDocument();
    expect(reloads).toBe(0);
  });

  it("System holds installation settings only, not the Vault list (#515)", async () => {
    window.history.replaceState({}, "", "/system"); show();
    expect(await screen.findByRole("heading", { level: 1, name: "System" })).toBeInTheDocument();
    for (const name of ["Recovery", "Folders and uploads", "Notifications and costs"]) expect(screen.getByRole("heading", { level: 2, name })).toBeInTheDocument();
    for (const name of ["Recovery Kit", "Metadata backups", "Source Volumes", "Failed uploads", "Email notifications", "Cost billed by AWS"]) expect(screen.getByRole("heading", { level: 3, name })).toBeInTheDocument();
    // The state is read without opening the row.
    expect(await screen.findByTestId("email-not-configured")).not.toBeVisible();
    expect(screen.getByTestId("setting-state-email")).toHaveTextContent("Not configured");
    expect(screen.getByTestId("setting-state-email")).toHaveAttribute("data-attention", "true");
    const main = screen.getByRole("main");
    expect(within(main).queryByText("Second")).not.toBeInTheDocument();
    expect(within(main).queryByRole("link", { name: /new vault|protect a folder/i })).not.toBeInTheDocument();
    expect(within(main).queryByRole("button", { name: /reconnect/i })).not.toBeInTheDocument();
  });

  it("shows the open problem count in the sidebar, not as a header button", async () => {
    show();
    expect(await screen.findByTestId("nav-problem-count")).toHaveTextContent("1");
    expect(within(screen.getByRole("banner")).queryByRole("button", { name: /problems/i })).not.toBeInTheDocument();
  });

  it("shows one actionable installation warning without blocking local browsing", async () => {
    blocked = true; window.history.replaceState({}, "", "/vaults/1/files"); show();
    await screen.findByText("Grant s3:GetBucketPublicAccessBlock");
    expect(screen.getAllByRole("heading", { name: "Cloud work is waiting for S3 readiness" })).toHaveLength(1);
    expect(screen.getByTestId("file-browser")).toBeInTheDocument();
  });

  it("keeps the remembered Vault out of the sidebar of a global page, without changing shared Session selection (#677)", async () => {
    localStorage.setItem("frostvault.home.1", "2"); show();
    const navigation = await screen.findByRole("navigation", { name: "Main navigation" });
    expect(within(navigation).getByRole("link", { name: "Overview" })).toBeInTheDocument();
    expect(within(navigation).queryByRole("link", { name: "Files" })).not.toBeInTheDocument();
    expect(within(navigation).queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
    expect(calls.some((url) => url.includes("/select"))).toBe(false);
  });

  it.each([[null, 1], ["2", 2], ["99", 1]])("opens the Vault remembered in this browser (%s), else the first listed: the Session names none (#805)", async (remembered, opened) => {
    const streams: string[] = [];
    vi.stubGlobal("EventSource", class {
      onerror = null;
      constructor(url: string) { streams.push(url); }
      addEventListener() {}
      close() {}
    });
    if (remembered) localStorage.setItem("frostvault.home.1", remembered);
    show();
    await waitFor(() => expect(streams.at(-1)).toMatch(new RegExp(`^/api/vaults/${opened}/catalog/events`)));
    expect(streams.every((url) => url.startsWith(`/api/vaults/${opened}/`))).toBe(true);
  });

  it("an invalid explicit Vault does not fall back to another Vault", async () => {
    window.history.replaceState({}, "", "/vaults/99/files"); show();
    await screen.findByRole("alert"); expect(screen.queryByTestId("file-browser")).not.toBeInTheDocument();
  });
});
