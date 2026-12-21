import type { components } from "../../api/schema";

export type LessonBlock = components["schemas"]["LessonBlock"];

/* The client's reading of the lesson convention, for a reply that is still streaming. The
 * server's (app/learning/lesson_blocks.py) is the record: once a turn ends, its blocks replace
 * this reading. Both are tested against tests/fixtures/lesson_blocks.json, which is what keeps
 * a block the learner watched being written the same block that was stored. */

const HEADING =
  /^\s{0,3}(?:#{1,4}\s*|\*\*)(idea|worked example|example|your turn|check)\b\s*(?:\*\*)?\s*[:\-–—]?\s*(?:\*\*)?\s*(.*?)\s*(?:\*\*|#*)\s*$/i;
const KINDS: Record<string, LessonBlock["kind"]> = {
  idea: "idea",
  example: "example",
  "worked example": "example",
  "your turn": "check",
  check: "check",
};
const STEP = /^\s{0,3}\d+[.)]\s+(.*)$/;

function finish(kind: LessonBlock["kind"], title: string, lines: string[]): LessonBlock {
  if (kind !== "example") return { kind, title, body: lines.join("\n").trim(), steps: [] };
  const body: string[] = [];
  const steps: string[] = [];
  for (const line of lines) {
    const step = STEP.exec(line);
    if (step) steps.push(step[1].trim());
    else if (steps.length && line.trim() && /^\s/.test(line))
      steps[steps.length - 1] += `\n${line.trim()}`;
    else if (steps.length && line.trim()) steps[steps.length - 1] += `\n\n${line.trim()}`;
    else body.push(line);
  }
  return { kind, title, body: body.join("\n").trim(), steps };
}

/** The blocks `text` is laid out in, or `[]` when it uses none of the headings. */
export function parseBlocks(text: string): LessonBlock[] {
  const blocks: LessonBlock[] = [];
  let lead: string[] = [];
  let current: [LessonBlock["kind"], string] | null = null;
  let lines: string[] = [];
  let fence = false;
  for (const line of text.split(/\r?\n/)) {
    if (line.trimStart().startsWith("```")) fence = !fence;
    const heading = fence ? null : HEADING.exec(line);
    if (!heading) {
      (current ? lines : lead).push(line);
      continue;
    }
    if (current) blocks.push(finish(current[0], current[1], lines));
    current = [KINDS[heading[1].toLowerCase()], heading[2].trim()];
    lines = blocks.length ? [] : lead;
    lead = [];
  }
  if (!current) return [];
  blocks.push(finish(current[0], current[1], lines));
  return blocks.filter((b) => b.body || b.steps?.length || b.kind === "check");
}

/** How a block is named to the learner, in the spine and above the block. */
export const BLOCK_LABEL: Record<LessonBlock["kind"], string> = {
  idea: "Idea",
  example: "Example",
  check: "Your turn",
};

/** `parseBlocks` for a reply still arriving: a last line that has only begun a heading
 * ("### Exa") is held back until it is a heading or plainly is not, rather than flashing in the
 * block above it for a token. */
export function parseLiveBlocks(text: string): LessonBlock[] {
  return parseBlocks(text.replace(/\n[ \t]*(?:#|\*\*)[^\n]*$/, ""));
}
