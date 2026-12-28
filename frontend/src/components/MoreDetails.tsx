import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * What helps to diagnose or to understand, closed until asked for
 * (docs/interface-texts.md). A string is split into paragraphs at newlines.
 */
export function MoreDetails({ label, children, className, testId }: {
  label: string; children: ReactNode; className?: string; testId?: string;
}) {
  if (!children) return null;
  return <details className={cn("text-sm text-muted", className)} data-testid={testId}>
    <summary className="min-h-11 w-fit cursor-pointer py-2.5 font-semibold text-ink">{label}</summary>
    <div className="grid gap-2 pb-2 break-words">
      {typeof children === "string" ? children.split("\n").map((line, index) => <p key={index}>{line}</p>) : children}
    </div>
  </details>;
}
