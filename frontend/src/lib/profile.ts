/** Turns a `snake_case` dimension key into a readable label — "optimal_challenge" -> "Optimal
 * challenge". */
export function humanizeKey(key: string): string {
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** Learner-profile dimension values are per-dimension shaped (float, string, list, or a nested
 * object — see app/learning/profile_estimators.py::DIMENSION_SPECS) with no single schema, so
 * this renders any of them generically rather than needing 12 bespoke formatters. */
export function formatDimensionValue(value: unknown): string {
  if (value == null) return "—";
  if (typeof value === "number") return String(Math.round(value * 100) / 100);
  if (typeof value === "string") return humanizeKey(value);
  if (Array.isArray(value)) return value.map(formatDimensionValue).join(", ");
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => `${humanizeKey(k)}: ${formatDimensionValue(v)}`)
      .join(" · ");
  }
  return String(value);
}

const FORMATS: Record<string, string> = {
  mcq: "Multiple choice",
  cloze: "Filling gaps in a passage",
  fill_blank: "Filling in a blank",
  short: "Short written answers",
  long: "Long written answers",
};

/** One belief behind a trait, named for the learner. */
export function beliefName(name: string): string {
  return FORMATS[name] ?? humanizeKey(name.replace(/[.:]/g, " "));
}

/** The belief that sits highest, named for the learner. */
export function bestBelief(beliefs: Record<string, { mean: unknown }>): string {
  const ranked = Object.entries(beliefs)
    .filter((entry): entry is [string, { mean: number }] => typeof entry[1].mean === "number")
    .sort(([, a], [, b]) => b.mean - a.mean);
  return ranked.length ? beliefName(ranked[0][0]).toLowerCase() : "too early to say";
}

/** Who the learner likes to take the lead, from 0 (them) to 1 (Guru). The same cut-offs Guru
 * acts on (`app/services/steering.py`). */
export function steeringWords(value: number): string {
  if (value >= 0.7) return "You like Guru to say what's next";
  if (value <= 0.3) return "You like to choose what's next";
  return "Somewhere in between";
}
