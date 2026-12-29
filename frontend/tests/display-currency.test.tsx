import { cleanup, fireEvent, renderHook, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";

import { configureApiClient, resetApiClientForTests, type DisplayCurrencyStatus, type GeneralOverview } from "@/api";
import { I18nProvider } from "@/i18n";
import { LIST_PRICES, MoneyContext, useMoney, type MoneySetting } from "@/money";
import { DisplayCurrencySection } from "@/pages/general/DisplayCurrencySection";
import { OverviewPage } from "@/pages/overview/OverviewPage";
import { createVaultAccessFetch, defaultBillingExport } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

afterEach(() => { cleanup(); resetApiClientForTests(); document.documentElement.lang = ""; });

const EUROS: MoneySetting = { currency: "EUR", vat_percent: 22, state: "ok", rates: { EUR: 1, USD: 1.25, GBP: 0.8 }, rates_date: "2026-12-28" };
const plain = (text: string | null) => (text ?? "").replace(/[\u00a0\u202f]/g, " ");

function moneyWith(setting: MoneySetting | null) {
  const wrapper = ({ children }: { children: ReactNode }) => <MoneyContext.Provider value={setting}>{children}</MoneyContext.Provider>;
  return renderHook(() => useMoney("en"), { wrapper }).result.current;
}

describe("useMoney (#916)", () => {
  it("converts dollars and adds VAT", () => {
    const { money, approx, changes } = moneyWith(EUROS);
    expect(money(10)).toBe("€9.76");
    expect(money(-10, { signed: true })).toBe("-€9.76");
    expect(money(8, { currency: "GBP" })).toBe("€12.20");
    expect(approx(10)).toBe("~€9.76");
    expect(approx(0.001)).toBe("< €0.01");
    expect(money(null)).toBe("—");
    expect(changes("USD")).toBe(true);
  });

  it("shows list prices as they are until the setting changes", () => {
    const { money, changes } = moneyWith(LIST_PRICES);
    expect(money(10)).toBe("$10.00");
    expect(changes("USD")).toBe(false);
  });

  it("never labels an amount with a currency it was not converted to", () => {
    const { money } = moneyWith({ ...EUROS, state: "missing", rates: {}, rates_date: null });
    expect(money(10)).toBe("$12.20");
  });

  it("shows no amount while the setting is being read", () => {
    const { money, total } = moneyWith(null);
    expect([money(10), total([1, 2])]).toEqual(["—", "—"]);
  });

  it("adds amounts as they read", () => {
    // 0.5 dollars are 0.488 euros: three rows of 0.49.
    expect(moneyWith(EUROS).total([0.5, 0.5, 0.5])).toBe("€1.47");
  });
});

describe("The Overview in the Display Currency", () => {
  it("converts the estimate and what AWS billed, and says how", async () => {
    configureApiClient({ fetch: createVaultAccessFetch({
      "GET /api/general/vaults": () => jsonResponse({ items: [] }),
      "GET /api/billing-export": () => jsonResponse({ ...defaultBillingExport, state: "ok", currency: "USD", periods: [{ period: "2026-11", total: 5, vaults_total: 5, vaults: [], installation: [] }] }),
      "GET /api/vaults/1/stats": () => jsonResponse({ states: { protected: 1 }, storage: {}, runtime: {} }),
    }, { locale: "en" }) });
    const overview = { vaults: [{ id: 1, uuid: "u", name: "Photos", lifecycle: "active", monthly_estimate: 10, open_problem_count: 0 }],
      open_problem_count: 0, month: "2026-12", monthly_estimate: 10, previous_month_delta: 1, currency: "USD" } as unknown as GeneralOverview;
    renderWithQueryClient(<I18nProvider><MoneyContext.Provider value={EUROS}><OverviewPage overview={overview} vaults={[{ id: 1, uuid: "u", name: "Photos" }] as never} /></MoneyContext.Provider></I18nProvider>);
    const tile = await screen.findByTestId("tile-cost");
    await waitFor(() => expect(within(tile).getByTestId("tile-cost-billed")).toHaveTextContent("€4.88"));
    expect(tile).toHaveTextContent("€9.76");
    expect(tile).toHaveTextContent("+€0.98");
    expect(screen.getByText(/converted from US dollars at the European Central Bank rate of Dec 28, 2026\. They include 22% VAT\./)).toBeInTheDocument();
  });
});

describe("«Currency and VAT» on the System page", () => {
  const initial: DisplayCurrencyStatus = { ...LIST_PRICES, currency: "USD", currencies: ["EUR", "GBP", "USD"] };

  function renderSection(answer: DisplayCurrencyStatus, saved?: DisplayCurrencyStatus) {
    const sent: unknown[] = [];
    let current = answer;
    configureApiClient({ fetch: createVaultAccessFetch({
      "GET /api/display-currency": () => jsonResponse(current),
      "PUT /api/display-currency": (init?: RequestInit) => { sent.push(JSON.parse(String(init?.body))); current = saved ?? current; return jsonResponse(current); },
    }, { locale: "it" }) });
    renderWithQueryClient(<I18nProvider><DisplayCurrencySection /></I18nProvider>);
    return sent;
  }

  it("starts in dollars without VAT and saves another currency", async () => {
    const sent = renderSection(initial, { ...initial, ...EUROS, currency: "EUR" });
    const state = await screen.findByTestId("setting-state-display-currency-setting");
    await waitFor(() => expect(state).toHaveTextContent("Dollaro statunitense · senza IVA"));
    const save = screen.getByRole("button", { name: "Salva valuta e IVA", hidden: true });
    expect(save).toBeDisabled();
    fireEvent.click(screen.getByRole("combobox", { name: /Valuta/, hidden: true }));
    fireEvent.click(await screen.findByRole("option", { name: /Euro \(EUR\)/, hidden: true }));
    fireEvent.change(screen.getByLabelText("IVA (%)"), { target: { value: "22" } });
    fireEvent.click(save);
    await waitFor(() => expect(state).toHaveTextContent("Euro · IVA 22%"));
    expect(sent).toEqual([{ currency: "EUR", vat_percent: 22 }]);
    expect(plain(screen.getByTestId("display-currency-note").textContent)).toBe(
      "Gli importi sono convertiti dai dollari USA al cambio della Banca centrale europea del 28 dic 2026. L’IVA al 22% è compresa.");
  });

  it("refuses a percentage that is not one", async () => {
    renderSection(initial);
    const vat = await screen.findByLabelText("IVA (%)");
    for (const value of ["", "-1", "101", "1.234"]) {
      fireEvent.change(vat, { target: { value } });
      expect(screen.getByRole("button", { name: "Salva valuta e IVA", hidden: true })).toBeDisabled();
    }
  });

  it("says when there is no rate yet, or an old one", async () => {
    renderSection({ ...initial, currency: "EUR", state: "missing" });
    await waitFor(() => expect(screen.getByTestId("setting-state-display-currency-setting")).toHaveTextContent("Cambio non disponibile"));
    expect(screen.getByTestId("display-currency-note")).toHaveTextContent("gli importi sono in dollari USA. L’IVA non è compresa. FrostVault riprova ogni ora.");
    cleanup();
    renderSection({ ...initial, ...EUROS, currency: "EUR", state: "stale" });
    await waitFor(() => expect(screen.getByTestId("setting-state-display-currency-setting")).toHaveTextContent("Cambio non aggiornato"));
    expect(screen.getByTestId("display-currency-note")).toHaveTextContent("gli importi usano il cambio del 28 dic 2026");
  });
});
