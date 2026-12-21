import type { components } from "../api/schema";

/** Turning the estimator's numbers into something a dashboard can honestly show.
 *
 * Ability is logit-scale (TECHNICAL_DESIGN §7.3's `E = sigmoid(θ - d)`), so the sigmoid of it
 * is the learner's **expected score on a question of average difficulty** — not the share of a
 * subject they understand. The two were being displayed as the same thing, and the gap is
 * widest exactly where it matters: an unassessed component sits at the prior, ability 0, which
 * reads as a confident-looking "50%" derived from no evidence at all.
 */
export function expectedScorePercent(ability: number): number {
  return Math.round((100 / (1 + Math.exp(-ability))) * 10) / 10;
}

/** How sure Guru is of a number, in plain words (W9). The bands on uncertainty are
 * v1-arbitrary, not calibrated against real outcome data. */
export function confidenceWords(uncertainty: number): string {
  if (uncertainty >= 0.7) return "still working it out";
  if (uncertainty >= 0.4) return "getting clearer";
  return "fairly sure";
}

/** Where one idea stands, as the learner sees it: the server's state and whether it was measured
 * or only inferred (W10), which this never works out for itself. A guess is never "mastered", and
 * "needs work" is a finding, so neither may look like "never checked". */
export type Standing = "untested" | "guess-weak" | "guess-shaky" | "weak" | "shaky" | "solid";

export const STANDING_LABEL: Record<Standing, string> = {
  untested: "Not checked yet",
  "guess-weak": "Guess: may need work",
  "guess-shaky": "Guess: may know it",
  weak: "Needs work",
  shaky: "Getting there",
  solid: "Mastered",
};

/** Why something is mastered, where the server only gives a reason for what is not. */
export const MASTERED_REASON = "You've shown this on your own, more than once and with a gap.";

export interface Reading {
  state?: components["schemas"]["State"] | null;
  basis?: components["schemas"]["Basis"] | null;
}

export function standingOf({ state, basis }: Reading): Standing {
  if (!state || state === "untested") return "untested";
  if (basis === "inferred") return state === "weak" ? "guess-weak" : "guess-shaky";
  return state;
}

/** The range an expected score sits in, as whole percentages, or null with nothing behind it. */
export function bandPercent(band: {
  band_low?: number | null;
  band_high?: number | null;
}): [number, number] | null {
  if (band.band_low == null || band.band_high == null) return null;
  return [Math.round(band.band_low * 100), Math.round(band.band_high * 100)];
}

/** How much of a subject or topic has been assessed at all. */
export function coverageLabel(assessed: number, total: number): string {
  if (total === 0) return "nothing to assess yet";
  if (assessed === 0) return "not assessed yet";
  return `${assessed} of ${total} assessed`;
}

/** The share of a subject's components that are mastered (0–1): what a subject's ring in the
 * rail shows. Mastered is the conservative estimate (V02), so this only grows on measured
 * evidence — unlike the expected score, it does not start at a flattering 50%. */
export function masteredShare(topics: { kcs: { mastered: boolean }[] }[]): number {
  const kcs = (topics ?? []).flatMap((t) => t.kcs ?? []);
  return kcs.length === 0 ? 0 : kcs.filter((k) => k.mastered).length / kcs.length;
}

/** Up to two letters naming a subject inside its ring: "Linear algebra" → "LA",
 * "Calculus" → "Ca". */
export function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 2).replace(/^./, (c) => c.toUpperCase());
  return (words[0][0] + words[1][0]).toUpperCase();
}
