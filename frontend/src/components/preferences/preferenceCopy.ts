/** Learner-facing words for preference values (S02). */
export const OPTION_LABELS: Record<string, string> = {
  auto: "Adapt to me",
  guided: "Guided",
  exploration: "Exploration",
  introductory: "Introductory",
  standard: "Standard",
  advanced: "Advanced",
  outline: "Outline",
  narrative: "Narrative",
  mnemonic: "Mnemonic",
  worked_examples: "Worked examples",
  fewer: "Fewer hints",
  some: "Some hints",
  more: "More hints",
  brisk: "Brisk",
  unhurried: "Unhurried",
  off: "Ask me first",
  on: "Check without asking",
  reference: "Reference works",
  trusted: "Trusted sources",
  wide: "The wider web",
};

export const optionLabel = (value: string) => OPTION_LABELS[value] ?? value;

/** Profile dimensions a setting overrides while it is pinned. */
export const OVERRIDDEN_DIMENSIONS: Record<string, string> = {
  help_seeking: "hints",
  persistence: "hints",
  pace: "pace",
  note_format: "note_format",
};

/** What each guidance mode means (V07/S11), carried over from the old guidance toggle. */
export const VALUE_CAPTIONS: Record<string, string> = {
  guided: "Guru can add a detour on its own when you are stuck.",
  exploration: "Guru offers detours; you decide.",
  off: "When an answer may be down to an earlier idea, Guru offers to check it.",
  on: "When an answer may be down to an earlier idea, Guru checks it straight away.",
  reference: "Wikipedia, Britannica and other encyclopedias and dictionaries only.",
  trusted: "Reference works, plus universities, journals, museums and governments.",
  wide: "Everything above, plus any other site. Those are less reliable, so on their own they never count as fully sourced.",
};
