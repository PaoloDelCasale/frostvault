import fs from "node:fs";
import type { Page } from "@playwright/test";

/** The Italian catalog: its labels are the longest, so layouts are checked with it. */
export const messages = JSON.parse(fs.readFileSync(new URL("../../../app/locales/it.json", import.meta.url), "utf8")) as Record<string, string>;

export type MockVault = { id: number; uuid: string; name: string };

/**
 * Serve the real SPA in Italian with fixed API answers, so a layout check does
 * not depend on a filesystem scan or touch the shared seeded Vaults. `answers`
 * maps a pathname to its JSON; any other endpoint answers `{}`.
 */
export async function mockApi(page: Page, vaults: MockVault[], answers: Record<string, unknown>): Promise<void> {
  const defaults: Record<string, unknown> = {
    "/api/i18n/catalog": { locale: "it", locales: ["en", "it"], messages },
    "/api/me": { id: 1, display_name: "Owner", csrf_token: "test-csrf", auth_method: "local", locale: "it", locales: ["en", "it"], vault: vaults[0] },
    "/api/vaults": { items: vaults },
    "/api/general": { vaults: [], open_problem_count: 0, month: "2026-11", monthly_estimate: 0, previous_month_delta: null, currency: "USD" },
    "/api/display-currency": { currency: "USD", vat_percent: 0, state: "not_needed", rates: {}, rates_date: null, currencies: ["EUR", "USD"] },
    "/api/version": { version: "0.27.0", state: "available", check_enabled: true, available_version: "0.28.0", release_notes_url: "https://github.com/PaoloDelCasale/frostvault/releases/tag/v0.28.0" },
    "/api/general/vaults": { items: [] },
    "/api/notifications": { items: [], unread_count: 0 },
  };
  await page.route((url) => url.pathname.startsWith("/api/"), async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    await route.fulfill({ json: answers[pathname] ?? defaults[pathname] ?? {} });
  });
}
