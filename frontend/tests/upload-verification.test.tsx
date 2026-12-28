import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { resetApiClientForTests } from "@/api";
import { VerificationEvidence } from "@/pages/archive/VerificationEvidence";
import { createVaultAccessFetch, defaultPolicy, loadCatalog, renderVaultAccess } from "./vault-settings-harness";
import { jsonResponse } from "./support/http";

afterEach(resetApiClientForTests);

describe("new-upload verification choice", () => {
  it("shows inherited deployment and effective modes and updates only the scoped override", async () => {
    const fetch = createVaultAccessFetch({
      "GET /api/vaults/7/operation-policy": () => jsonResponse({ ...defaultPolicy, upload_verification: null, global_upload_verification: "s3_checksum", effective_upload_verification: "s3_checksum" }),
      "PUT /api/vaults/7/operation-policy": (init) => {
        expect(JSON.parse(String(init?.body))).toEqual({ upload_verification: "read_back" });
        return jsonResponse({ ...defaultPolicy, upload_verification: "read_back", global_upload_verification: "s3_checksum", effective_upload_verification: "read_back" });
      },
    });
    renderVaultAccess({ vaultId: 7, fetchImpl: fetch });
    const select = await screen.findByRole("combobox", { name: "Check of new uploads" });
    expect(select).toHaveValue("inherit");
    await waitFor(() => expect(screen.getByTestId("setting-state-verification")).toHaveTextContent("S3 check"));
    const user = userEvent.setup();
    const save = screen.getByRole("button", { name: "Save upload check" });
    expect(save).toBeDisabled();
    expect(screen.queryByText(/AWS may charge for retrieval/)).toBeNull();
    await user.selectOptions(select, "read_back");
    // The cost of the choice is visible before it is saved.
    expect(screen.getByText(/AWS may charge for retrieval/)).toBeInTheDocument();
    expect(fetch.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
    await user.click(save);
    await waitFor(() => expect(screen.getByTestId("setting-state-verification")).toHaveTextContent("Full read-back"));
    expect(save).toBeDisabled();
    expect(fetch.mock.calls.some(([url, init]) => String(url) === "/api/vaults/7/operation-policy" && init?.method === "PUT")).toBe(true);
    expect(screen.getByText(/The choice applies to new uploads only/)).toBeInTheDocument();
  });
  it("inherit sends null rather than a mutable global setting", async () => {
    const fetch = createVaultAccessFetch({
      "GET /api/vaults/1/operation-policy": () => jsonResponse({ ...defaultPolicy, upload_verification: "read_back", global_upload_verification: "s3_checksum", effective_upload_verification: "read_back" }),
      "PUT /api/vaults/1/operation-policy": (init) => {
        expect(JSON.parse(String(init?.body))).toEqual({ upload_verification: null });
        return jsonResponse({ ...defaultPolicy, upload_verification: null, global_upload_verification: "s3_checksum", effective_upload_verification: "s3_checksum" });
      },
    });
    renderVaultAccess({ fetchImpl: fetch });
    const select = await screen.findByRole("combobox", { name: "Check of new uploads" });
    const user = userEvent.setup();
    await user.selectOptions(select, "inherit");
    await user.click(screen.getByRole("button", { name: "Save upload check" }));
    await waitFor(() => expect(screen.getByTestId("setting-state-verification")).toHaveTextContent("S3 check"));
  });
  it.each(["en", "it"] as const)("shows actual fallback/method/egress evidence in %s, not today's policy", (locale) => {
    const catalog = loadCatalog(locale);
    const t = (key: string) => catalog[key] ?? key;
    render(<VerificationEvidence requested="s3_checksum" method="read_back" fallback="checksum_missing" egress={1234} t={t} />);
    expect(screen.getByRole("status")).toHaveTextContent(catalog["verification.checksum_missing"]!);
    expect(screen.getByText(new RegExp(catalog["verification.egress"]!))).toBeInTheDocument();
    expect(screen.getByText(`${catalog["verification.method"]}: ${catalog["verification.read_back"]}`)).toBeInTheDocument();
  });
});
