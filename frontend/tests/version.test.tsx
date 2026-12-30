import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { configureApiClient, resetApiClientForTests, type VersionStatus } from "@/api";
import { I18nProvider } from "@/i18n";
import { ShellVersion } from "@/layout/ShellVersion";
import { VersionSection } from "@/pages/general/VersionSection";
import { createVaultAccessFetch, defaultVersion } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";
import { renderWithQueryClient } from "./support/queryClient";

afterEach(() => { cleanup(); resetApiClientForTests(); document.documentElement.lang = ""; });

const NOTES = "https://github.com/PaoloDelCasale/frostvault/releases/tag/v";
const NEWER: VersionStatus = { ...defaultVersion, state: "available", available_version: "0.28.0", release_notes_url: `${NOTES}0.28.0` };
const OFF: VersionStatus = { ...defaultVersion, state: "off", check_enabled: false };

describe("The version in the navigation (#924)", () => {
  it("is always there and leads to its row on the System page", () => {
    renderWithQueryClient(<ShellVersion status={defaultVersion} />);
    const link = screen.getByRole("link", { name: "Version 0.27.0" });
    expect(link).toHaveAttribute("href", "/system#version");
    expect(link).not.toHaveAttribute("data-update");
  });

  it("is highlighted and names a newer release", () => {
    renderWithQueryClient(<ShellVersion status={NEWER} rail />);
    expect(screen.getByRole("link", { name: "Version 0.27.0, 0.28.0 available" })).toHaveAttribute("data-update", "true");
  });

  it("shows nothing for a build without a version", () => {
    const { container } = renderWithQueryClient(<ShellVersion status={{ ...defaultVersion, version: null, state: "unversioned", release_notes_url: null }} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("«Version» on the System page (#924)", () => {
  function renderSection(answer: VersionStatus, saved: VersionStatus = answer) {
    const sent: unknown[] = [];
    configureApiClient({ fetch: createVaultAccessFetch({
      "GET /api/version": () => jsonResponse(answer),
      "PUT /api/version": (init?: RequestInit) => { sent.push(JSON.parse(String(init?.body))); return jsonResponse(saved); },
    }, { locale: "it" }) });
    renderWithQueryClient(<I18nProvider><VersionSection /></I18nProvider>);
    return sent;
  }

  it("says how to update and links to the notes of the newer release", async () => {
    renderSection(NEWER);
    await waitFor(() => expect(screen.getByTestId("setting-state-version")).toHaveTextContent("Disponibile 0.28.0"));
    expect(screen.getByTestId("setting-state-version")).toHaveAttribute("data-attention", "true");
    expect(screen.getByTestId("version-status")).toHaveTextContent("È disponibile la versione 0.28.0, ora usi la 0.27.0. Per aggiornare, scarica la nuova immagine e ricrea il container.");
    const notes = screen.getByRole("link", { name: "Novità della 0.28.0", hidden: true });
    expect(notes).toHaveAttribute("href", `${NOTES}0.28.0`);
    expect(notes).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("switches the check off at once", async () => {
    const sent = renderSection(defaultVersion, OFF);
    const check = await screen.findByRole("checkbox", { name: "Cerca nuove versioni", hidden: true });
    expect(screen.getByTestId("version-status")).toHaveTextContent("Usi la versione più recente, la 0.27.0.");
    fireEvent.click(check);
    await waitFor(() => expect(check).not.toBeChecked());
    expect(sent).toEqual([{ check_enabled: false }]);
    expect(screen.getByTestId("version-status")).toHaveTextContent("FrostVault non ne cerca di più recenti.");
  });

  it("offers no check for a build without a version", async () => {
    renderSection({ ...defaultVersion, version: null, state: "unversioned", release_notes_url: null });
    await waitFor(() => expect(screen.getByTestId("setting-state-version")).toHaveTextContent("Non è una release"));
    expect(screen.queryByRole("checkbox", { hidden: true })).toBeNull();
    expect(screen.queryByRole("link", { hidden: true })).toBeNull();
  });
});
