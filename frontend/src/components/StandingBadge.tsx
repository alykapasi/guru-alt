import { CircleCheck, CircleDashed, CircleDot, CircleHelp, TriangleAlert } from "lucide-react";
import { STANDING_LABEL, type Standing } from "../lib/mastery";

const LOOK: Record<Standing, { icon: typeof CircleDot; tone: string }> = {
  untested: { icon: CircleDashed, tone: "border-dashed border-base-content/40" },
  "guess-weak": { icon: CircleHelp, tone: "border-dotted border-warning text-warning" },
  "guess-shaky": { icon: CircleHelp, tone: "border-dotted border-primary text-primary" },
  weak: { icon: TriangleAlert, tone: "border-warning text-warning" },
  shaky: { icon: CircleDot, tone: "border-primary bg-primary/10" },
  solid: { icon: CircleCheck, tone: "border-success text-success" },
};

/** Where Guru thinks one idea stands. Each state has its own words, icon and outline, so a guess
 * never passes for a measurement, nor "not checked" for "weak", even without colour. */
export function StandingBadge({ standing }: { standing: Standing }) {
  const { icon: Icon, tone } = LOOK[standing];
  return (
    <span
      className={`text-caption inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 whitespace-nowrap ${tone}`}
    >
      <Icon size={13} aria-hidden />
      {STANDING_LABEL[standing]}
    </span>
  );
}
