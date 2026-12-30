import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { configureApiClient, resetApiClientForTests, statsRefreshMs, type GeneralOverview, type StatsResponse } from "@/api";
import { I18nProvider } from "@/i18n";
import { OverviewPage } from "@/pages/overview/OverviewPage";
import { createVaultAccessFetch } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

const progress = { step: "traversal", done: 96000, total: 142000, percent: 53.4, remaining_seconds: 118, steps: [] };
const stats = (runtime: object) => ({ states: { protected: 1 }, storage: {}, runtime }) as unknown as StatsResponse;

function renderOverview(first: object) {
  resetApiClientForTests();
  configureApiClient({ fetch: createVaultAccessFetch({
    "GET /api/general/vaults": () => jsonResponse({ items: [] }),
    "GET /api/vaults/1/stats": () => jsonResponse(stats(first)),
    "GET /api/vaults/2/stats": () => jsonResponse(stats({ scanning: false, scan_progress: null })),
  }, { locale: "en" }) });
  renderWithQueryClient(<I18nProvider><OverviewPage
    overview={{ vaults: [], open_problem_count: 0, month: "2026-12", monthly_estimate: 0, previous_month_delta: null, currency: "EUR" } as unknown as GeneralOverview}
    vaults={[{ id: 1, uuid: "u1", name: "Photos" }, { id: 2, uuid: "u2", name: "Music" }] as never} /></I18nProvider>);
}

describe("The running scan on the Overview (#930)", () => {
  it("shows a thin bar under the name of the Vault that is scanning, and under no other", async () => {
    renderOverview({ scanning: true, scan_progress: progress });
    for (const list of ["overview-table", "overview-cards"]) {
      const shown = await within(await screen.findByTestId(list)).findAllByTestId("overview-scan");
      expect(shown).toHaveLength(1);
      expect(shown[0]).toHaveTextContent("Scan 53%");
      expect(within(shown[0]).getByRole("progressbar", { name: "Scan of Photos" })).toHaveAttribute("aria-valuenow", "53");
    }
  });

  it("invents no percentage while there is none", async () => {
    renderOverview({ scanning: true, scan_progress: { ...progress, percent: null } });
    const [shown] = await screen.findAllByTestId("overview-scan");
    expect(shown).toHaveTextContent("Scan in progress");
    expect(within(shown).getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  });

  it("refreshes every ten seconds only while a scan runs, from the registration on", () => {
    expect(statsRefreshMs(undefined)).toBe(60_000);
    expect(statsRefreshMs(stats({ scanning: false, scan_progress: null }))).toBe(60_000);
    expect(statsRefreshMs(stats({ scanning: true }))).toBe(10_000);
    expect(statsRefreshMs(stats({ scanning: false, scan_progress: progress }))).toBe(10_000);
  });
});
