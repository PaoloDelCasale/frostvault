import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";

import { MoreDetails } from "@/components/MoreDetails";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

/** Settings of one kind under a heading: a list of rows to open. */
export function SettingsGroup({ id, title, danger, children }: { id: string; title: string; danger?: boolean; children: ReactNode }) {
  return <section aria-labelledby={`settings-group-${id}`} className="grid min-w-0 gap-2" data-settings-group={id}>
    <h2 id={`settings-group-${id}`} className={cn("text-lg font-bold", danger && "text-destructive")}>{title}</h2>
    <div className={cn("grid min-w-0 divide-y divide-line rounded-panel border bg-surface", danger ? "border-[var(--state-problem-bg)]" : "border-line")}>{children}</div>
  </section>;
}

/**
 * One setting (docs/interface-texts.md): its name and current state, opened by
 * a tap. Inside: one sentence, the controls, then the longer help, closed.
 *
 * A link such as «Controlla protezione» names its row (`#protection`): the row
 * opens, scrolls into view and is highlighted briefly.
 */
export function SettingsRow({ id, title, state, attention, summary, more, lazy, children }: {
  id: string; title: string;
  /** The current value, read without opening the row. */
  state?: ReactNode;
  /** The state is one to look at: paused, off, or not readable. */
  attention?: boolean;
  summary?: ReactNode;
  more?: string;
  /** Mount the controls only once the row is opened. */
  lazy?: boolean;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const linked = window.location.hash === `#${id}`;
  const section = useRef<HTMLElement>(null);
  const details = useRef<HTMLDetailsElement>(null);
  const [highlighted, setHighlighted] = useState(linked);
  const [opened, setOpened] = useState(false);
  useEffect(() => {
    setHighlighted(linked);
    if (!linked) return;
    if (details.current) details.current.open = true;
    section.current?.scrollIntoView?.({ block: "start" });
    const timer = window.setTimeout(() => setHighlighted(false), 4000);
    return () => window.clearTimeout(timer);
  }, [linked]);
  return <section ref={section} id={id} aria-labelledby={`settings-${id}`} data-section={id} data-highlighted={highlighted ? "true" : undefined}
    className={cn("min-w-0 scroll-mt-4 transition-shadow", highlighted && "rounded-panel ring-2 ring-ring ring-offset-2 ring-offset-bg")}>
    <details ref={details} className="group/row" onToggle={(event) => { if (event.currentTarget.open) setOpened(true); }}>
      <summary className="relative flex min-h-14 cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-0.5 py-3 pl-4 pr-12 sm:pl-5 sm:pr-14 [&::-webkit-details-marker]:hidden">
        <h3 id={`settings-${id}`} className="min-w-0 flex-1 basis-40 font-semibold">{title}</h3>
        {state !== undefined && <span data-testid={`setting-state-${id}`} data-attention={attention ? "true" : undefined}
          className={cn("min-w-0 break-words text-sm", attention ? "rounded-badge bg-[var(--state-pending-bg)] px-2 py-0.5 font-semibold text-[var(--state-pending-fg)]" : "text-muted")}>{state}</span>}
        <ChevronDown aria-hidden="true" className="absolute right-4 top-1/2 size-5 -translate-y-1/2 text-muted transition-transform group-open/row:rotate-180 sm:right-5" />
      </summary>
      <div className="grid min-w-0 gap-4 px-4 pb-4 sm:px-5 sm:pb-5">
        {summary && <p className="text-sm text-muted">{summary}</p>}
        {(!lazy || opened) && children}
        {more && <MoreDetails label={t("ui.more_details")}>{more}</MoreDetails>}
      </div>
    </details>
  </section>;
}
