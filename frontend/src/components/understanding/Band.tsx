import { bandPercent } from "../../lib/mastery";

/** How sure Guru is: the range the learner's expected score sits in. Wide means unsure. Nothing
 * is drawn for an idea with nothing behind it. */
export function Band({
  of,
}: {
  of: { band_low?: number | null; band_high?: number | null; basis?: string | null };
}) {
  const band = bandPercent(of);
  if (!band) return null;
  const [low, high] = band;
  return (
    <span className="flex w-full flex-col gap-1">
      <span aria-hidden className="bg-base-300 relative h-1.5 w-full rounded-full">
        <span
          className={`absolute inset-y-0 rounded-full ${
            of.basis === "inferred" ? "border-primary border border-dotted" : "bg-primary"
          }`}
          style={{ left: `${low}%`, width: `${Math.max(high - low, 3)}%` }}
        />
      </span>
      <span className="text-caption text-base-content/70">
        {low}–{high}%<span className="sr-only"> likely score</span>
      </span>
    </span>
  );
}
