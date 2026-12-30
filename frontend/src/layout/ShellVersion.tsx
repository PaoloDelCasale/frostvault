import { CircleArrowUp } from "lucide-react";

import type { VersionStatus } from "@/api";
import { cn } from "@/lib/utils";
import { systemUrl } from "@/router";
import { shellLabel, type ShellTranslator } from "./labels";

/**
 * The version in use, at the bottom of the navigation (#924). A newer release
 * highlights it; either way it opens its row on the System page. `rail` keeps
 * only the number below lg.
 */
export function ShellVersion({ status, t, onNavigate, rail }: { status?: VersionStatus; t?: ShellTranslator; onNavigate?: () => void; rail?: boolean }) {
  if (!status?.version) return null;
  const { version, available_version: available } = status;
  const inUse = shellLabel(t, "version.in_use", "Version {version}", { version });
  const newer = available && shellLabel(t, "version.available", "{version} available", { version: available });
  return <a href={systemUrl("version")} data-testid="app-version" data-update={newer ? "true" : undefined}
    aria-label={newer ? `${inUse}, ${newer}` : inUse} onClick={() => onNavigate?.()}
    className={cn("flex min-h-11 min-w-0 shrink-0 items-center gap-3 rounded-lg px-3 py-2 text-xs text-muted no-underline hover:bg-green-soft",
      newer && "bg-green-soft text-[var(--state-both-fg)]",
      rail && "max-lg:flex-col max-lg:justify-center max-lg:gap-1 max-lg:px-0 max-lg:text-[11px]")}>
    {newer && <CircleArrowUp className={cn("size-4 shrink-0 text-green", rail && "max-lg:size-5")} aria-hidden="true" />}
    <span className="grid min-w-0">
      <span className={cn(newer && rail && "max-lg:hidden")}>{rail ? <><span className="max-lg:hidden">{inUse}</span><span className="lg:hidden">{version}</span></> : inUse}</span>
      {newer && <strong className="font-semibold">{rail ? <><span className="max-lg:hidden">{newer}</span><span className="lg:hidden">{available}</span></> : newer}</strong>}
    </span>
  </a>;
}
