import type { Door } from "../../api/sse";

/** The ways into a chat (W9), in the learner's words. The last two are marked, so they are only
 * offered where there is a subject for the answer to count towards. */
export const DOORS: { door: Door; label: string; hint: string; marked: boolean }[] = [
  {
    door: "problem",
    label: "Help with a problem",
    hint: "Bring something you're stuck on. Guru gives you the next step, not the answer.",
    marked: false,
  },
  {
    door: "explain",
    label: "Explain this",
    hint: "Ask about any idea. Nothing is marked.",
    marked: false,
  },
  {
    door: "quiz",
    label: "Quiz me",
    hint: "One question on what you're learning now. It counts.",
    marked: true,
  },
  {
    door: "teach_back",
    label: "Let me teach it",
    hint: "Explain what you're learning now, and Guru marks how well you know it.",
    marked: true,
  },
];

/** What choosing a door says for the learner, where nothing more is needed from them. */
export const DOOR_OPENERS: Partial<Record<Door, string>> = {
  quiz: "Quiz me.",
  teach_back: "Let me teach it back to you.",
};

/** What the message box asks for, where something is. */
export const DOOR_PROMPTS: Partial<Record<Door, string>> = {
  problem: "Type the problem, and how far you got…",
  explain: "What should I explain?",
};

export function asDoor(value: string | null): Door | null {
  return DOORS.find((d) => d.door === value)?.door ?? null;
}
