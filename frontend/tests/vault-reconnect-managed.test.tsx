import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { configureApiClient, resetApiClientForTests, type GeneralVault } from "@/api";
import { I18nProvider } from "@/i18n/I18nProvider";
import { ReconnectVaultDialog } from "@/pages/general/ReconnectVaultDialog";
import { jsonResponse as json } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

const messages = JSON.parse(readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../app/locales/en.json"), "utf8"));
const uuid = "11111111-1111-1111-1111-111111111111";
function vault(sourceRoot: string): GeneralVault {
  return { id: 7, uuid, name: "Photos", paused: false, lifecycle: "reconnect_required", source_root: sourceRoot, s3_bucket: "frostvault-test", s3_region: "eu-south-1", s3_prefix: `vaults/${uuid}/`, root_released_at: null, dedicated_bucket: false, retention_lock_days: null, vault_deletion_status: null, bucket_provisioning: null };
}
const browsed: string[] = [];
function setup(target: GeneralVault, refusal?: Response) {
  const bodies: unknown[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/i18n/catalog")) return json({ locale: "en", locales: ["en", "it"], messages });
    if (url.startsWith("/api/source-volumes/photos/browse")) {
      browsed.push(url);
      return json({ volume_alias: "photos", relative_path: "", items: [
        { name: "album", relative_path: "album", navigable: true, selectable: true, occupation: null },
      ] });
    }
    if (url === "/api/general/source-volumes") {
      return json({ items: [{ alias: "photos", path: "/sources/photos", access: "rw", health: "ok", diagnostic: null, vault_count: 0 }] });
    }
    if (url === "/api/vaults/7/reconnect") {
      bodies.push(JSON.parse(String(init?.body)));
      if (refusal) return refusal;
      return json({ vault_id: 7, source_root: target.source_root, reconnect_state: "scan_required", full_scan_required: true });
    }
    throw new Error(`Unexpected request ${url}`);
  });
  configureApiClient({ fetch: fetchMock, csrfToken: "csrf" });
  renderWithQueryClient(<I18nProvider>
    <ReconnectVaultDialog vault={target} open onOpenChange={() => {}} onNotice={() => {}} onCompleted={async () => {}} />
  </I18nProvider>);
  return bodies;
}
afterEach(() => { resetApiClientForTests(); vi.restoreAllMocks(); });

describe("Reconnect of a managed Vault (#641)", () => {
  it("offers the Vault's own managed folder and sends its uuid as the folder", async () => {
    const bodies = setup(vault(`/sources/managed/${uuid}`));
    const select = await screen.findByLabelText("Source Volume");
    await waitFor(() => expect(screen.getByRole("option", { name: "photos · Healthy" })).toBeInTheDocument());
    await userEvent.selectOptions(select, "managed");
    expect(screen.queryByLabelText(messages["general.reconnect_path"])).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Reason (optional)"), "restored backup");
    await userEvent.click(screen.getByRole("button", { name: "Use this folder" }));
    await waitFor(() => expect(bodies).toEqual([{ volume_alias: "managed", relative_path: uuid, reason: "restored backup" }]));
  });

  it("never offers managed to a Vault on a custom Source Volume", async () => {
    setup(vault("/sources/photos/album"));
    await screen.findByRole("option", { name: "photos · Healthy" });
    expect(screen.queryByRole("option", { name: messages["general.reconnect_own_managed"] })).not.toBeInTheDocument();
  });

  it("picks the folder with the Source Volume browser, not a typed path (#656)", async () => {
    const bodies = setup(vault("/sources/photos/old"));
    const select = await screen.findByLabelText("Source Volume");
    await screen.findByRole("option", { name: "photos · Healthy" });
    expect(screen.queryByRole("textbox", { name: messages["general.reconnect_path"] })).not.toBeInTheDocument();
    await userEvent.selectOptions(select, "photos");
    const group = await screen.findByRole("group", { name: messages["general.reconnect_path"] });
    const confirm = screen.getByRole("button", { name: "Use this folder" });
    expect(confirm).toBeDisabled();
    await userEvent.click(await within(group).findByRole("button", { name: "Select album" }));
    expect(within(group).getByRole("button", { name: "Selected: album" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(confirm);
    await waitFor(() => expect(bodies).toEqual([{ volume_alias: "photos", relative_path: "album", reason: "" }]));
    // The Vault's own root is not "occupied" while reconnecting it.
    expect(browsed.every((url) => url.includes("reconnect_vault_id=7"))).toBe(true);
  });

  it("says what to do when the folder is not writable, with owner and mode in the details (#905)", async () => {
    setup(vault("/sources/photos/old"), json({ detail: "not writable", message_key: "api.reconnect_destination_not_writable",
      message_params: { path: "/sources/photos/album", identity: "99:100", groups: "100", owner: "0:0", mode: "0755" } }, 409));
    await screen.findByRole("option", { name: "photos · Healthy" });
    await userEvent.selectOptions(screen.getByLabelText("Source Volume"), "photos");
    await userEvent.click(await screen.findByRole("button", { name: "Select album" }));
    await userEvent.click(screen.getByRole("button", { name: "Use this folder" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("FrostVault cannot write to /sources/photos/album. Give it write access to the folder, then try again.");
    expect(screen.getByTestId("reconnect-error-details")).not.toHaveAttribute("open");
    expect(screen.getByTestId("reconnect-error-details")).toHaveTextContent("belongs to 0:0 with mode 0755");
  });

  it("focuses the first field on open and names the close button in the UI language (#656)", async () => {
    setup(vault("/sources/photos/old"));
    const select = await screen.findByLabelText("Source Volume");
    await waitFor(() => expect(select).toHaveFocus());
    expect(screen.getByRole("button", { name: messages["ui.close"] })).toBeInTheDocument();
  });
});
