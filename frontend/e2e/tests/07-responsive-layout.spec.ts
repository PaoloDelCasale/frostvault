import { expect, test, type Page } from "@playwright/test";

import { mockApi } from "../helpers/mockApi";

const GIB = 1024 ** 3;
const VAULTS = [
  { name: "Family Archive", states: { protected: 1200, cloud_only: 1800 }, state: "protected", local: 20.5, cloud: 100.5, cost: 0.1, problems: 0 },
  { name: "Photos", states: { protected: 150000, cloud_only: 1500 }, state: "protected", local: 500.5, cloud: 510.5, cost: 0.5, problems: 0 },
  { name: "Documents and accounting records", states: { protected: 40, unconfirmed: 18000 }, state: "unconfirmed", local: 10.5, cloud: 10.5, cost: 10.5, problems: 13 },
].map((vault, index) => ({ ...vault, id: index + 1, uuid: `vault-${index + 1}` }));

/** What the Owner sees: words cut in half and content cut off by its box. */
function layoutDefects(page: Page) {
  return page.evaluate(() => {
    const defects: string[] = [];
    const shown = (element: Element) => element.getClientRects().length > 0 && !element.closest(".sr-only, .skip-link");
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const text = texts.currentNode as Text;
      if (!text.parentElement || !shown(text.parentElement)) continue;
      for (const word of text.data.matchAll(/\S+/g)) {
        const range = document.createRange();
        range.setStart(text, word.index);
        range.setEnd(text, word.index + word[0].length);
        if (new Set([...range.getClientRects()].map((box) => Math.round(box.top))).size > 1) defects.push(`split word: ${word[0]}`);
      }
    }
    for (const element of document.querySelectorAll("main *, [data-testid=sidebar] *")) {
      if (shown(element) && getComputedStyle(element).overflowX !== "visible" && element.scrollWidth > element.clientWidth + 1) {
        defects.push(`cut off by ${element.scrollWidth - element.clientWidth} px: ${element.textContent?.slice(0, 40)}`);
      }
    }
    const { scrollWidth, clientWidth } = document.documentElement;
    if (scrollWidth > clientWidth) defects.push(`page wider than the screen: ${scrollWidth} > ${clientWidth}`);
    return defects;
  });
}

// A foldable closed (413) and unfolded (815 upright, 899 on its side), then the
// narrowest screen with the full sidebar. CI renders with DejaVu Sans, wider
// than phone fonts: what fits here fits there.
for (const { width, nav, vaults, files } of [
  { width: 375, nav: "drawer", vaults: "cards", files: "cards" },
  { width: 413, nav: "drawer", vaults: "cards", files: "cards" },
  { width: 815, nav: "rail", vaults: "table", files: "table" },
  { width: 899, nav: "rail", vaults: "table", files: "table" },
  { width: 1024, nav: "sidebar", vaults: "table", files: "table" },
]) {
  test(`Overview and Files fit a ${width}px screen`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await mockApi(page, VAULTS.map(({ id, uuid, name }) => ({ id, uuid, name })), {
      "/api/general": {
        vaults: VAULTS.map(({ id, uuid, name, cost, problems }) => ({ id, uuid, name, lifecycle: "active", monthly_estimate: cost, open_problem_count: problems })),
        open_problem_count: 13, month: "2026-11", monthly_estimate: 11.77, previous_month_delta: -0.2, currency: "USD",
        archived_vaults: { count: 12, bytes: 1023 * GIB, monthly_estimate: 0.54 }, metadata_backups: { copies: 14, bytes: 3 * GIB, monthly_estimate: 0.07 },
      },
      ...Object.fromEntries(VAULTS.map(({ id, states, state, local, cloud }) => [`/api/vaults/${id}/stats`, {
        states, last_known_states: states, protection_state: state, storage: { local_bytes: local * GIB, cloud_bytes: cloud * GIB }, active_jobs: 0, manual_upload: false,
      }])),
      "/api/vaults/1/files": { items: [
        { type: "directory", name: "fotografie", path: "fotografie", item_count: 3, total_size: 300 * GIB, state: "protected", state_counts: { protected: 2, cloud_only: 1 } },
        { type: "file", name: "contabilità.ods", path: "contabilità.ods", local_exists: 1, local_size: 1023 * 1024, modified_at: "2026-11-08T22:00:00+00:00", state: "protected" },
      ], total: 2, aggregate_status: "ready" },
      "/api/vaults/1/jobs": { groups: [] },
    });

    await page.goto("/");
    const overview = page.getByTestId(`overview-${vaults}`);
    await expect(overview.getByText("150.000 / 151.500")).toBeVisible();
    await expect(page.getByTestId(`overview-${vaults === "table" ? "cards" : "table"}`)).toBeHidden();
    if (vaults === "table") await expect(overview.getByRole("columnheader")).toHaveCount(7);
    await expect(page.getByTestId(vaults === "table" ? "overview-cost-total" : "overview-cost-card")).toBeVisible();
    const sidebar = page.getByTestId("sidebar");
    if (nav === "drawer") await expect(sidebar).toBeHidden();
    else {
      await expect(sidebar.getByTestId("nav-problem-count")).toBeVisible();
      // The version in use stays in sight at the bottom, a newer one named (#924).
      const version = sidebar.getByTestId("app-version");
      await expect(version).toBeInViewport({ ratio: 1 });
      await expect(version).toContainText("0.28.0");
      const { width: sidebarWidth } = (await sidebar.boundingBox())!;
      if (nav === "rail") expect(sidebarWidth).toBeLessThan(100);
      else expect(sidebarWidth).toBeGreaterThan(200);
    }
    expect(await layoutDefects(page)).toEqual([]);

    await page.goto("/vaults/1/files");
    const list = page.getByTestId(`file-list-${files}`);
    await expect(list.getByText("contabilità.ods")).toBeVisible();
    await expect(page.getByTestId(`file-list-${files === "table" ? "cards" : "table"}`)).toBeHidden();
    // No room for the «Modified» column at these widths: the date is under the name.
    if (files === "table") await expect(list.getByTestId("modified-under-name")).toBeVisible();
    expect(await layoutDefects(page)).toEqual([]);
  });
}
