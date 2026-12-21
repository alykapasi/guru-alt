import { describe, expect, it } from "vitest";
import shared from "../../../../tests/fixtures/reply_parts.json";
import { REPLY_WORD_LIMIT, replyParts } from "./replyParts";

const count = (text: string) => text.split(/\s+/).filter(Boolean).length;
const prose = (n: number) => `${Array(n).fill("word").join(" ")}.`;

describe("a reply cut into parts", () => {
  it("uses the limit the tutor is told", () => {
    expect(REPLY_WORD_LIMIT).toBe(shared.word_limit);
  });

  it.each(shared.cases)("$name", ({ paragraphs, parts }) => {
    expect(replyParts(paragraphs.map(prose).join("\n\n")).map(count)).toEqual(parts);
  });

  it("cuts one endless paragraph between sentences", () => {
    const text = Array(30).fill("Here is a sentence of exactly nine words now.").join(" ");
    const parts = replyParts(text);
    expect(parts.length).toBeGreaterThan(1);
    expect(parts.every((p) => count(p) <= REPLY_WORD_LIMIT && p.endsWith("."))).toBe(true);
    expect(parts.join(" ")).toBe(text);
  });

  it("cuts a long list between its items, keeping their numbers", () => {
    const items = Array.from({ length: 10 }, (_, i) => `${i + 1}. ${prose(20)}`);
    const parts = replyParts(items.join("\n"));
    expect(parts.join("\n")).toBe(items.join("\n"));
    expect(parts[1]).toMatch(/^\d+\. /);
  });

  it("never cuts inside a code sample or a displayed equation", () => {
    const code = `\`\`\`\n${prose(60)}\n\n${prose(60)}\n\`\`\``;
    const maths = `$$\nx = 1\n\ny = 2\n$$`;
    const parts = replyParts([prose(100), code, maths].join("\n\n"));
    expect(parts).toEqual([prose(100), `${code}\n\n${maths}`]);
  });
});
