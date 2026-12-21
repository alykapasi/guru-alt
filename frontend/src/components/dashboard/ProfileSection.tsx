import { RotateCcw, Sparkles } from "lucide-react";
import { usePreferences, useProfile, useRefreshProfile, useResetDimension } from "../../api/hooks";
import { OVERRIDDEN_DIMENSIONS } from "../preferences/preferenceCopy";
import type { components } from "../../api/schema";
import {
  beliefName,
  bestBelief,
  formatDimensionValue,
  humanizeKey,
  steeringWords,
} from "../../lib/profile";

type Dimension = components["schemas"]["DimensionRead"];

/** What a trait rests on, one tap away (W9): what was counted, and each belief behind it with how
 * sure Guru is of that one. */
function Evidence({ dimension }: { dimension: Dimension }) {
  const beliefs = Object.entries(dimension.beliefs ?? {});
  if (!dimension.observation && beliefs.length === 0) return null;
  return (
    <details className="text-caption text-base-content/70 mt-0.5">
      <summary className="cursor-pointer">Why Guru thinks this</summary>
      <div className="flex flex-col gap-1 pt-1">
        {dimension.observation && <p>{dimension.observation}</p>}
        {beliefs.length > 1 && (
          <ul className="list-disc pl-5">
            {beliefs.map(([name, belief]) => (
              <li key={name}>
                {beliefName(name)}: {belief.band}
              </li>
            ))}
          </ul>
        )}
      </div>
    </details>
  );
}

/** The learner profile — "how you learn," evidence-based behavioral dimensions, not VARK (see
 * MASTERPLAN §4/CLAUDE.md's key decisions). Generic key/value rendering since each dimension's
 * value is independently shaped (see app/learning/profile_estimators.py).
 *
 * Each row shows the backend's `label` and `observation` rather than a title-cased key (S44).
 * These are proxies, not measured traits: "Reading level: 8.5" reads as a finding about the
 * learner, when the number is a readability score of their own chat messages. The catalog
 * carries the honest description; this only has to show it. */
export function ProfileSection() {
  const { data } = useProfile();
  const refresh = useRefreshProfile();
  const reset = useResetDimension();
  const { data: preferences } = usePreferences();
  // Settings the learner pinned (S02): the inferred dimensions behind them no longer steer.
  const pinned = new Set((preferences ?? []).filter((p) => p.value !== "auto").map((p) => p.key));

  return (
    <div className="bg-base-100 border-base-300 flex flex-col gap-4 rounded-box border p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-h2">Your learner profile</h2>
        <button
          onClick={() => refresh.mutate()}
          disabled={refresh.isPending}
          className="btn btn-outline btn-sm"
        >
          <Sparkles size={14} />
          Refresh
        </button>
      </div>
      <p className="text-caption text-base-content/70">
        Read from your most recent answers and messages.
      </p>
      {!data || data.dimensions.length === 0 ? (
        <p className="text-caption text-base-content/70">
          Nothing learned about how you learn yet — practice a bit, then refresh.
        </p>
      ) : (
        <div className="flex flex-col gap-1">
          {data.dimensions.map((d) => (
            <div
              key={d.key}
              className="hover:bg-base-200 flex items-start justify-between gap-4 rounded-field px-3 py-2"
            >
              <div className="min-w-0">
                <p className="text-body flex flex-wrap items-baseline gap-x-3">
                  <span>{d.label || humanizeKey(d.key)}</span>
                  <span className="text-caption text-base-content/70">
                    {d.band === "fairly sure"
                      ? "Guru is fairly sure"
                      : "Guru is still working this out"}
                  </span>
                </p>
                <p className="text-caption text-base-content/70 break-words">
                  {d.key === "steering" && typeof d.value === "number"
                    ? steeringWords(d.value)
                    : d.key === "format_beliefs"
                      ? `Best so far: ${bestBelief(d.beliefs ?? {})}`
                      : formatDimensionValue(d.value)}
                </p>
                <Evidence dimension={d} />
                {d.paused && (
                  <p className="text-caption text-base-content/70 mt-0.5">
                    Paused — not updated while Guru isn&apos;t remembering your conversations
                  </p>
                )}
                {pinned.has(OVERRIDDEN_DIMENSIONS[d.key]) && (
                  <p className="text-caption text-base-content/70 mt-0.5">
                    Your setting overrides this
                  </p>
                )}
              </div>
              <button
                onClick={() => reset.mutate(d.key)}
                aria-label={`Reset ${d.label || humanizeKey(d.key)}`}
                className="hover:bg-base-300 shrink-0 rounded-field p-1.5"
              >
                <RotateCcw size={13} />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
