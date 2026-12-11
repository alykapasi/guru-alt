import { describe, expect, it } from "vitest";
import { normaliseLatexDelimiters } from "./latexdelims";

/** What the rewrite may touch is decided by the Markdown parser, not a pattern: four spaces of
 * indentation are code after a blank line and ordinary continuation text inside a list item. */
describe("normaliseLatexDelimiters", () => {
  it("leaves an indented code block after a blank line alone", () => {
    const source = "Some prose.\n\n    \\(x\\) stays literal\n";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("leaves a tab-indented code block alone", () => {
    const source = "Prose.\n\n\t\\[y\\]\n";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("still rewrites a list item's indented continuation", () => {
    const source = "1. First point\n\n    where \\(x > 0\\) holds\n";
    expect(normaliseLatexDelimiters(source)).toBe("1. First point\n\n    where $x > 0$ holds\n");
  });

  it("leaves fenced and inline code alone", () => {
    const source = "```tex\n\\(a\\)\n```\nand `\\(b\\)` but \\(c\\)";
    expect(normaliseLatexDelimiters(source)).toBe("```tex\n\\(a\\)\n```\nand `\\(b\\)` but $c$");
  });

  it("rewrites display math across lines outside code", () => {
    expect(normaliseLatexDelimiters("\\[\na + b\n\\]")).toBe("$$a + b$$");
  });

  it("treats an unclosed fence mid-stream as code to the end", () => {
    const source = "```\n\\(x\\)";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("returns text with no delimiters untouched", () => {
    expect(normaliseLatexDelimiters("    plain")).toBe("    plain");
  });

  it("reads a bracketed line holding a TeX command as display math", () => {
    expect(normaliseLatexDelimiters("We get\n[ \\frac{a}{b} = c ]\nok")).toBe(
      "We get\n$$\\frac{a}{b} = c$$\nok",
    );
  });

  it("reads brackets on their own lines around a TeX body as display math", () => {
    expect(normaliseLatexDelimiters("[\n\\sqrt{2}\n]")).toBe("$$\\sqrt{2}$$");
  });

  it("leaves a bracketed aside with no TeX in it alone", () => {
    const source = "[ see the note above ]\n[\nplain\n]";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("wraps an environment written with no delimiters", () => {
    expect(normaliseLatexDelimiters("\\begin{aligned} a &= b \\end{aligned}")).toBe(
      "$$\\begin{aligned} a &= b \\end{aligned}$$",
    );
  });

  it("turns a display-only environment into one KaTeX accepts anywhere", () => {
    expect(normaliseLatexDelimiters("\\begin{align*} a &= b \\end{align*}")).toBe(
      "$$\\begin{aligned} a &= b \\end{aligned}$$",
    );
    expect(normaliseLatexDelimiters("\\begin{equation} E = mc^2 \\end{equation}")).toBe(
      "$$E = mc^2$$",
    );
  });

  it("does not wrap an environment already inside display math", () => {
    expect(normaliseLatexDelimiters("\\[\\begin{pmatrix}1\\end{pmatrix}\\]")).toBe(
      "$$\\begin{pmatrix}1\\end{pmatrix}$$",
    );
    const source = "$$\\begin{cases}x\\end{cases}$$";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("escapes dollar amounts so they are not read as mathematics", () => {
    expect(normaliseLatexDelimiters("It costs $5 and $10 total.")).toBe(
      "It costs \\$5 and \\$10 total.",
    );
    expect(normaliseLatexDelimiters("Only $3.50 each.")).toBe("Only \\$3.50 each.");
  });

  it("keeps an expression that starts with a digit", () => {
    const source = "Solve $5x + 3 = 8$ and $2\\pi r$.";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });

  it("leaves a dollar inside code alone", () => {
    const source = "Run `echo $1` now";
    expect(normaliseLatexDelimiters(source)).toBe(source);
  });
});
