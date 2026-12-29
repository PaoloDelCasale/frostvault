import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { configureApiClient, resetApiClientForTests, type GeneralOverview } from "@/api";
import { I18nProvider } from "@/i18n";
import { sumOfCents } from "@/lib/format";
import { OverviewPage } from "@/pages/overview/OverviewPage";
import { createVaultAccessFetch } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

const GIB = 1024 ** 3;
const vault = (id: number, name: string, monthly_estimate: number, lifecycle = "active") => ({ id, uuid: `u${id}`, name, lifecycle, monthly_estimate, open_problem_count: 0 });
const NOTHING = { bytes: 0, monthly_estimate: 0 };

function renderOverview(extra: object) {
  resetApiClientForTests();
  configureApiClient({ fetch: createVaultAccessFetch({
    "GET /api/general/vaults": () => jsonResponse({ items: [] }),
    "GET /api/vaults/1/stats": () => jsonResponse({ states: { protected: 1 }, storage: {}, runtime: {} }),
    "GET /api/vaults/2/stats": () => jsonResponse({ states: { protected: 1 }, storage: {}, runtime: {} }),
  }, { locale: "en" }) });
  const overview = { vaults: [vault(1, "Photos", 1.184), vault(2, "Music", 0.124), vault(3, "Old", 0.544, "tombstone")],
    open_problem_count: 0, month: "2026-11", monthly_estimate: 1.92, previous_month_delta: null, currency: "EUR", ...extra } as unknown as GeneralOverview;
  renderWithQueryClient(<I18nProvider><OverviewPage overview={overview}
    vaults={[{ id: 1, uuid: "u1", name: "Photos" }, { id: 2, uuid: "u2", name: "Music" }] as never} /></I18nProvider>);
}

describe("The Monthly Estimate on the Overview (#915)", () => {
  it("shows archived Vaults and backups as rows, and a total that is the sum of the rows", async () => {
    renderOverview({ archived_vaults: { count: 1, bytes: 539 * GIB, monthly_estimate: 0.544 }, metadata_backups: { copies: 7, bytes: 3 * GIB, monthly_estimate: 0.068 } });
    const table = within(await screen.findByTestId("overview-table"));
    await waitFor(() => expect(table.getByTestId("overview-extra-archived")).toHaveTextContent("Archived Vaults (1)539.0 GiB€0.54"));
    expect(table.getByTestId("overview-extra-backups")).toHaveTextContent("FrostVault backups3.0 GiB€0.07");
    // 1.18 + 0.12 + 0.54 + 0.07: what the rows say, not 1.92 rounded once.
    expect(table.getByTestId("overview-cost-total")).toHaveTextContent("Monthly total€1.91");
    expect(screen.getByTestId("tile-cost")).toHaveTextContent("€1.91");
    expect(screen.getByTestId("overview-cost-card")).toHaveTextContent("Monthly total€1.91");
  });

  it("shows no extra row when only the listed Vaults are in the cloud", async () => {
    renderOverview({ archived_vaults: { count: 1, ...NOTHING }, metadata_backups: { copies: 0, ...NOTHING } });
    expect(await screen.findByTestId("tile-cost")).toHaveTextContent("€1.30");
    expect(screen.queryByTestId("overview-cost-total")).toBeNull();
    expect(screen.queryByTestId("overview-cost-card")).toBeNull();
  });
});

describe("sumOfCents", () => {
  it("adds the amounts as they are shown", () => expect(sumOfCents([0.014, 0.014, 0.014])).toBe(0.03));
});
