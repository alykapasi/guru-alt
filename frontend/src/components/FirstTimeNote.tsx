import type { ReactNode } from "react";
import { Info } from "lucide-react";
import { useFirstTime } from "../hooks/useFirstTime";

/** One plain sentence about how Guru works, shown beside the first thing it explains and never
 * again (W9). There is no tour: this is all the explaining Guru does about itself. */
export function FirstTimeNote({
  what,
  where,
  className = "",
  children,
}: {
  what: "your-turn" | "map-change" | "confidence";
  /** The place it appears in; the first one seen keeps it. */
  where: string | null | undefined;
  className?: string;
  children: ReactNode;
}) {
  if (!useFirstTime(what, where)) return null;
  return (
    <p
      role="note"
      className={`text-caption text-base-content/80 bg-primary/10 rounded-field flex gap-2 px-3 py-2 ${className}`}
    >
      <Info size={16} aria-hidden className="text-primary mt-0.5 shrink-0" />
      <span>{children}</span>
    </p>
  );
}
