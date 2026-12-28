import type { MessageParams } from "@/i18n/translate";

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** The text of `<key>.details`, or nothing when the message has none (docs/interface-texts.md). */
export function detailsOf(t: Translate, key: string | null | undefined, params?: MessageParams): string {
  if (!key) return "";
  const name = `${key}.details`;
  const text = t(name, params as Record<string, string | number> | undefined);
  return text === name ? "" : text;
}

/** The details of a Job message, whose parameters are stored as JSON text. */
export function jobDetails(t: Translate, job: { message_key?: string | null; message_params?: string | null }): string {
  let params: MessageParams = {};
  try {
    const parsed: unknown = JSON.parse(job.message_params || "{}");
    if (parsed && typeof parsed === "object") params = parsed as MessageParams;
  } catch {
    // Unreadable parameters leave the placeholders visible: show no details.
    return "";
  }
  return detailsOf(t, job.message_key, params);
}
