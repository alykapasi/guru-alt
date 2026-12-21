/** The longest stretch of plain prose shown at once (W9), in words. The same number the tutor is
 * told in `app/services/reply_format.py`; `tests/fixtures/reply_parts.json` keeps them equal. */
export const REPLY_WORD_LIMIT = 150;

const words = (text: string) => text.split(/\s+/).filter(Boolean).length;

/** Paragraphs, lists and the like, keeping a code sample or a displayed equation whole. */
function chunks(text: string): string[] {
  const out: string[] = [];
  let current: string[] = [];
  let fence = false;
  let maths = false;
  for (const line of text.split("\n")) {
    if (line.trimStart().startsWith("```")) fence = !fence;
    else if (!fence && (line.match(/\$\$/g)?.length ?? 0) % 2 === 1) maths = !maths;
    if (!line.trim() && !fence && !maths) {
      if (current.length) out.push(current.join("\n"));
      current = [];
    } else {
      current.push(line);
    }
  }
  if (current.length) out.push(current.join("\n"));
  return out;
}

/** A single stretch longer than the limit, cut where a reader would pause: between a list's
 * items, or between sentences. Code, tables and displayed equations are never cut. */
function pieces(chunk: string): { text: string; glue: string }[] {
  if (words(chunk) <= REPLY_WORD_LIMIT || /^\s*(```|\||\$\$)/.test(chunk)) {
    return [{ text: chunk, glue: "\n\n" }];
  }
  const list = /^\s{0,3}(?:[-*+]|\d+[.)])\s/;
  const cut = list.test(chunk)
    ? chunk.split(/\n(?=\s{0,3}(?:[-*+]|\d+[.)])\s)/)
    : chunk.split(/(?<=[.!?])\s+(?=[A-Z0-9"'(*$])/);
  const glue = list.test(chunk) ? "\n" : " ";
  return cut.map((text, i) => ({ text, glue: i === 0 ? "\n\n" : glue }));
}

/** A reply as the parts it is read in: whole when it is short enough, otherwise cut so that no
 * part runs past the limit. Joining the parts gives back everything the tutor wrote. */
export function replyParts(text: string): string[] {
  if (words(text) <= REPLY_WORD_LIMIT) return [text];
  const parts: string[] = [];
  let current = "";
  for (const { text: next, glue } of chunks(text).flatMap(pieces)) {
    if (current && words(current) + words(next) > REPLY_WORD_LIMIT) {
      parts.push(current);
      current = next;
    } else {
      current = current ? current + glue + next : next;
    }
  }
  if (current) parts.push(current);
  return parts;
}
