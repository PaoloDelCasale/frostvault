import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";

import { apiQueryKeys, fetchVersion, updateReleaseCheck } from "@/api";
import { SavedIndicator } from "@/components/SavedIndicator";
import { SettingsRow } from "@/components/SettingsRow";
import { useSavedFlash } from "@/components/useSavedFlash";
import { useI18n } from "@/i18n";
import { errorMessage } from "@/lib/errorMessage";

/** «Version» on the System page (#924): the release in use, the newest one and the Release Check. */
export function VersionSection() {
  const { t } = useI18n();
  const client = useQueryClient();
  const query = useQuery({ queryKey: apiQueryKeys.version, queryFn: fetchVersion });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, flashSaved] = useSavedFlash();
  const data = query.data;
  const available = data?.available_version;
  async function toggle(enabled: boolean) {
    setBusy(true);
    setError("");
    try {
      // The sidebar follows at once.
      client.setQueryData(apiQueryKeys.version, await updateReleaseCheck({ check_enabled: enabled }));
      flashSaved();
    } catch (cause) {
      setError(errorMessage(cause, t));
    } finally {
      setBusy(false);
    }
  }
  return <SettingsRow id="version" title={t("version.title")} attention={Boolean(query.error || available)} more={t("version.details")}
    state={query.error ? t("system.state_unreadable") : data && (available ? t("version.available", { version: available }) : data.version ?? t("version.state_unversioned"))}>
    {query.error ? <p role="alert" className="text-sm text-destructive">{errorMessage(query.error, t)}</p>
      : !data ? <p role="status" className="text-sm text-muted">{t("ui.loading")}</p> : <>
        <div className="grid gap-1 text-sm">
          <p role="status" data-testid="version-status">{t(`version.${data.state}_text`, { version: data.version ?? "", available: available ?? "" })}</p>
          {data.release_notes_url && <a className="flex min-h-11 w-fit items-center gap-1.5 font-semibold text-green underline underline-offset-4" href={data.release_notes_url} target="_blank" rel="noopener noreferrer">
            {t("version.notes", { version: available ?? data.version ?? "" })}<ExternalLink className="size-4" aria-hidden="true" /></a>}
        </div>
        {data.version && <div className="flex flex-wrap items-center gap-x-3">
          <label className="flex min-h-11 items-center gap-3 font-semibold">
            <input type="checkbox" className="size-5 accent-[var(--green)]" checked={data.check_enabled} disabled={busy} onChange={(event) => void toggle(event.target.checked)} />
            {t("version.check")}
          </label>
          <SavedIndicator visible={saved} />
        </div>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </>}
  </SettingsRow>;
}
