import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { configureApiClient, resetApiClientForTests } from "@/api";
import { I18nProvider } from "@/i18n/I18nProvider";
import { RecoveryKitSection } from "@/pages/general/RecoveryKitSection";
import { jsonResponse as json } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

const messages = JSON.parse(readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../app/locales/en.json"), "utf8"));
function renderSection() {
  renderWithQueryClient(<I18nProvider><RecoveryKitSection /></I18nProvider>);
}
afterEach(() => { resetApiClientForTests(); vi.restoreAllMocks(); });

describe("Installation Recovery Kit", () => {
  it("shows one fingerprint-bound custody action and a durable dated file-count warning", async () => {
    const fingerprint = "a".repeat(24);
    const status = { configured: true, fingerprint, custody_acknowledged: false, acknowledged_at: null,
      system_bucket: { name: "frostvault-system-k3x9q0ab", region: "eu-south-1", origin: "created", ready: true },
      metadata_restore: { backup_created_at: "2026-11-02T10:00:00Z", updated_files: 42 } };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
      if (url === "/api/recovery-kit/custody") {
        expect(JSON.parse(String(init?.body))).toEqual({ fingerprint });
        return json({ ...status, custody_acknowledged: true, acknowledged_at: "2026-11-03" });
      }
      if (url === "/api/recovery-kit") return json(status);
      if (url === "/api/recovery-kit/kept-cloud-keys") return json({ vaults: [] });
      throw new Error(`Unexpected request ${url}`);
    });
    configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
    renderSection();
    expect(await screen.findByText(fingerprint)).toBeInTheDocument();
    expect(screen.getByTestId("recovery-kit-system-bucket"))
      .toHaveTextContent("System Bucket: frostvault-system-k3x9q0ab (eu-south-1)");
    const warning = screen.getByTestId("metadata-restore-warning");
    expect(warning).toHaveTextContent(/Nov 2, 2026, \d{1,2}:\d{2}\s?[AP]M/);
    expect(warning).not.toHaveTextContent("2026-11-02T");
    expect(warning).toHaveTextContent("42 files updated");
    // Read without opening the row; the kit's own state asks to store it.
    expect(within(warning).getByText(/Reconnect every Vault/)).toBeVisible();
    expect(screen.getByTestId("setting-state-recovery-kit")).toHaveTextContent("To store outside this server");
    await userEvent.click(screen.getByRole("button", { name: /I have stored/i }));
    expect(await screen.findByText("You confirmed that the current kit is stored outside this server.")).toBeInTheDocument();
    expect(screen.getByTestId("setting-state-recovery-kit")).toHaveTextContent("Stored outside this server");
    expect(screen.getByTestId("metadata-restore-warning")).toBeInTheDocument();
  });

  it("explains that the kit waits for a backup in the System Bucket and to keep the previous kit", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
      if (url === "/api/recovery-kit") return json({ configured: false, fingerprint: null, awaiting_backup: true,
        system_bucket: { name: "frostvault-system-k3x9q0ab", region: "eu-south-1", origin: "created", ready: true },
        custody_acknowledged: false, acknowledged_at: null, metadata_restore: null });
      if (url === "/api/recovery-kit/kept-cloud-keys") return json({ vaults: [] });
      throw new Error(`Unexpected request ${url}`);
    });
    configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
    renderSection();
    const notice = await screen.findByTestId("recovery-kit-awaiting-backup");
    expect(notice).toHaveTextContent("must reach the System Bucket frostvault-system-k3x9q0ab (eu-south-1)");
    expect(notice).toHaveTextContent("keep your previous kit");
    expect(notice).toHaveTextContent("names the bucket that holds the earlier backups");
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument();
  });

  it("names each Vault with Kept Cloud Keys and links to its files, hidden when there are none (#880)", async () => {
    const vaults = [
      { vault_id: 3, vault_name: "Immich", browsable: true, files: 5 },
      { vault_id: 4, vault_name: "Docs", browsable: true, files: 1 },
      { vault_id: 7, vault_name: "Old", browsable: false, files: 2 },
    ];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
      if (url === "/api/recovery-kit/kept-cloud-keys") return json({ vaults });
      return json({ configured: true, fingerprint: "c".repeat(24), custody_acknowledged: true, acknowledged_at: null, metadata_restore: null });
    });
    configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
    renderSection();
    const kept = await screen.findByTestId("kept-cloud-keys");
    expect(kept).toHaveTextContent("have an older name in the cloud");
    expect(screen.getByRole("link", { name: "Immich: 5 files under a previous name" })).toHaveAttribute("href", "/vaults/3/files?kept_key=1");
    expect(screen.getByRole("link", { name: "Docs: 1 file under a previous name" })).toHaveAttribute("href", "/vaults/4/files?kept_key=1");
    // A stopped Vault has no file list to open: named, not linked.
    expect(kept).toHaveTextContent("Old: 2 files under a previous name");
    expect(screen.queryByRole("link", { name: /^Old:/ })).toBeNull();
  });

  it("shows no Kept Cloud Keys block when no Vault has any", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
      if (url === "/api/recovery-kit/kept-cloud-keys") return json({ vaults: [] });
      return json({ configured: true, fingerprint: "d".repeat(24), custody_acknowledged: true, acknowledged_at: null, metadata_restore: null });
    });
    configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
    renderSection();
    expect(await screen.findByText("d".repeat(24))).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input) === "/api/recovery-kit/kept-cloud-keys")).toBe(true));
    expect(screen.queryByTestId("kept-cloud-keys")).toBeNull();
  });

  it("reports stale custody without displaying or logging any kit material", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
      if (url.endsWith("/custody")) return json({ detail: "fingerprint changed" }, 409);
      return json({ configured: true, fingerprint: "b".repeat(24), custody_acknowledged: false, acknowledged_at: null, metadata_restore: null });
    });
    configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /I have stored/i }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("The kit changed"));
    expect(fetchMock.mock.calls.some(([input]) => String(input).endsWith("/download"))).toBe(false);
  });
});
