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

/** v1-arbitrary bands on uncertainty, matching TECHNICAL_DESIGN §7.4's own target UX language
 * ("Calculus 62% (wide)") — not calibrated against real outcome data. */
export function masteryQualifier(uncertainty: number): string {
  if (uncertainty >= 0.7) return "wide";
  if (uncertainty >= 0.4) return "developing";
  return "confident";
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
