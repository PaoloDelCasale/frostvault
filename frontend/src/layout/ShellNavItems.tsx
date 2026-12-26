import type { ComponentType, ReactNode } from "react";
import { CircleAlert, FolderOpen, LayoutDashboard, Server, Settings } from "lucide-react";

import { ProblemCount } from "@/components/ProblemCount";
import { cn } from "@/lib/utils";
import { vaultFilesUrl, vaultSettingsUrl } from "@/router";
import { shellLabel, type ShellTranslator } from "./labels";
import type { ShellSection } from "./types";

function NavLink({ href, icon: Icon, label, active, onNavigate, badge, nested, ariaLabel, rail }: {
  ariaLabel?: string; href: string; icon: ComponentType<{ className?: string; "aria-hidden"?: boolean }>; label: string; active: boolean;
  onNavigate?: () => void; badge?: ReactNode; nested?: boolean; rail?: boolean;
}) {
  return <a href={href} aria-label={ariaLabel} aria-current={active ? "page" : undefined} onClick={() => onNavigate?.()}
    className={cn("flex min-h-11 min-w-0 items-center gap-3 rounded-lg px-3 text-sm font-semibold text-ink no-underline hover:bg-green-soft",
      nested && "pl-5", rail && "max-lg:relative max-lg:min-h-14 max-lg:flex-col max-lg:justify-center max-lg:gap-1 max-lg:px-0 max-lg:text-[11px] max-lg:font-medium",
      active && "bg-green-soft text-[var(--state-both-fg)]")}>
    <Icon className={cn("size-4 shrink-0", rail && "max-lg:size-5", active ? "text-green" : "text-muted")} aria-hidden={true} />
    <span className={cn("min-w-0 flex-1 truncate", rail && "max-lg:w-full max-lg:flex-none max-lg:text-center")}>{label}</span>{badge}
  </a>;
}

/**
 * Fixed destinations only: the Vault list lives in the header switcher and
 * the Overview, file filters live in the browser. `rail` narrows the items
 * below lg to an icon over its label.
 */
export function ShellNavItems({ section, currentVault, openProblems, t, onNavigate, rail }: {
  section?: ShellSection; currentVault?: { id: number; name: string }; openProblems?: number;
  t?: ShellTranslator; onNavigate?: () => void; rail?: boolean;
}) {
  const problems = openProblems === undefined ? null
    : <ProblemCount count={openProblems} testId="nav-problem-count" className={rail ? "max-lg:absolute max-lg:top-1 max-lg:left-1/2 max-lg:ml-1.5 max-lg:px-1.5 max-lg:text-[10px]" : undefined} />;
  return <div className="grid min-w-0 gap-1">
    <NavLink href="/" icon={LayoutDashboard} label={shellLabel(t, "nav.overview", "Overview")} active={section === "overview"} rail={rail} onNavigate={onNavigate} />
    {currentVault && <div className={cn("mt-3 grid gap-1", rail && "max-lg:mt-2 max-lg:border-t max-lg:border-line max-lg:pt-2")} role="group" aria-label={currentVault.name}>
      <p className={cn("truncate px-3 pb-1 text-xs font-semibold text-muted", rail && "max-lg:hidden")} title={currentVault.name}>{currentVault.name}</p>
      <NavLink href={vaultFilesUrl(currentVault.id)} icon={FolderOpen} label={shellLabel(t, "nav.files", "Files")} active={section === "files"} rail={rail} onNavigate={onNavigate} />
      <NavLink href={vaultSettingsUrl(currentVault.id)} icon={Settings} label={shellLabel(t, "nav.settings", "Settings")} active={section === "settings"} rail={rail} onNavigate={onNavigate} />
    </div>}
    <div className={cn("mt-3 grid gap-1 border-t border-line pt-3", rail && "max-lg:mt-2 max-lg:pt-2")}>
      <NavLink href="/problems" icon={CircleAlert} label={shellLabel(t, "nav.problems", "Problems")} active={section === "problems"} rail={rail} onNavigate={onNavigate} badge={problems}
        ariaLabel={openProblems === undefined ? undefined : shellLabel(t, "nav.problems_open", "Problems: {count} open", { count: openProblems })} />
      <NavLink href="/system" icon={Server} label={shellLabel(t, "nav.system", "System")} active={section === "system"} rail={rail} onNavigate={onNavigate} />
    </div>
  </div>;
}
