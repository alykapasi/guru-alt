import { describe, expect, it } from "vitest";
import cases from "../../../../tests/fixtures/lesson_blocks.json";
import { parseBlocks } from "./lessonBlocks";

/** The same cases the server's parser is tested against (tests/test_lesson_blocks.py). */
describe("the lesson convention, read while a reply streams", () => {
  it.each(cases.map((c) => [c.name, c] as const))("%s", (_, c) => {
    expect(parseBlocks(c.text)).toEqual(c.blocks);
  });

  it("reads a half-written lesson as far as it goes", () => {
    const blocks = parseBlocks("### Idea: Slope\nSlope is rise over run.\n### Exa");
    expect(blocks.map((b) => b.kind)).toEqual(["idea"]);
    expect(blocks[0].body).toBe("Slope is rise over run.\n### Exa");
  });
});
