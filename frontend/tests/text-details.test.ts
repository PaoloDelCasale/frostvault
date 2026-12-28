import { describe, expect, it } from "vitest";

import { detailsOf, jobDetails } from "@/lib/textDetails";

const catalog: Record<string, string> = { "job.x": "Could not write.", "job.x.details": "Owned by {owner}." };
const t = (key: string, params: Record<string, string | number> = {}) =>
  (catalog[key] ?? key).replace(/\{(\w+)\}/g, (match, name: string) => name in params ? String(params[name]) : match);

describe("text details (#904)", () => {
  it("returns the details of a message, or nothing when it has none", () => {
    expect(detailsOf(t, "job.x", { owner: "1000" })).toBe("Owned by 1000.");
    expect(detailsOf(t, "job.y")).toBe("");
    expect(detailsOf(t, null)).toBe("");
  });

  it("reads the parameters a Job stores as JSON and never shows a placeholder", () => {
    expect(jobDetails(t, { message_key: "job.x", message_params: '{"owner":"1000"}' })).toBe("Owned by 1000.");
    expect(jobDetails(t, { message_key: "job.x", message_params: "{broken" })).toBe("");
  });
});
