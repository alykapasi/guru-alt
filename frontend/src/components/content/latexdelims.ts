import { fromMarkdown } from "mdast-util-from-markdown";
import { gfm } from "micromark-extension-gfm";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { math } from "micromark-extension-math";
import { mathFromMarkdown } from "mdast-util-math";

/**
 * Every way a model writes mathematics we have seen it write, in one alternation so that the
 * earliest match wins: `\[\begin{aligned}…\end{aligned}\]` is one display, not a display with
 * an environment wrapped a second time inside it.
 *
 * 1. `\[…\]`, 2. `\(…\)` — what LaTeX itself prescribes.
 * 3. `[ \frac{a}{b} ]` on a line of its own, 4. the same with the brackets on their own lines —
 *    what small models write when they have half-learned 1 and 2. Only taken when the body
 *    holds a TeX command, so a bracketed aside in ordinary prose is never touched.
 * 5. `\begin{env}…\end{env}` with no delimiters at all.
 */
const MATH =
  /\\\[([\s\S]+?)\\\]|\\\((.+?)\\\)|^[ \t]*\[[ \t]+([^\n]*?\\[A-Za-z][^\n]*?)[ \t]+\][ \t]*$|^[ \t]*\[[ \t]*\n([\s\S]+?)\n[ \t]*\][ \t]*$|(\\begin\{([A-Za-z]+)\*?\}[\s\S]*?\\end\{\6\*?\})/gm;

/** Anything that could start one of the forms above; text with none is returned unparsed. */
const MAYBE_MATH = /\\[([]|\\begin\{|^[ \t]*\[/m;

/** Display-only environments KaTeX rejects inside `$…$`, mapped to the ones it accepts there.
 * The bare environment may sit mid-sentence, where it becomes inline math. */
const INLINE_SAFE: Record<string, string> = {
  align: "aligned",
  gather: "gathered",
  equation: "",
};

/** `$` followed by a digit that opens no mathematics: `$5 and $10`, `costs $3.50.` */
const MONEY = /(^|[^\\$])\$(?=\d)/;

/** Nodes whose text the learner is meant to read exactly as written. */
const VERBATIM = new Set(["code", "inlineCode", "math", "inlineMath"]);

interface Node {
  type: string;
  position?: { start: { offset?: number }; end: { offset?: number } };
  children?: Node[];
}

function environment(env: string, name: string): string {
  const swap = INLINE_SAFE[name];
  if (swap === undefined) return env;
  const body = env.replace(/^\\begin\{[^}]*\}/, "").replace(/\\end\{[^}]*\}$/, "");
  return swap ? `\\begin{${swap}}${body}\\end{${swap}}` : body.trim();
}

function rewrite(prose: string): string {
  return prose.replace(
    MATH,
    (
      whole,
      display?: string,
      inline?: string,
      bare?: string,
      bareBlock?: string,
      env?: string,
      name?: string,
    ) => {
      if (display !== undefined) return `$$${display.trim()}$$`;
      if (inline !== undefined) return `$${inline.trim()}$`;
      if (bare !== undefined) return `$$${bare.trim()}$$`;
      if (bareBlock !== undefined) {
        return /\\[A-Za-z]/.test(bareBlock) ? `$$${bareBlock.trim()}$$` : whole;
      }
      if (env !== undefined && name !== undefined) return `$$${environment(env, name)}$$`;
      return whole;
    },
  );
}

/** Whether a `$` at `at` opens currency rather than mathematics: nothing closes it on the same
 * line, or what it would enclose reads as words ("5 and "), which no expression does. */
function isMoney(line: string, at: number): boolean {
  const close = line.indexOf("$", at + 1);
  if (close === -1) return true;
  const body = line.slice(at + 1, close);
  return /(^|[^\\A-Za-z])[A-Za-z]{3,}/.test(body.replace(/\\[A-Za-z]+/g, ""));
}

/** Escapes each currency `$` outside code, left to right — so `$5 and $10` escapes the first
 * because it would enclose a word, and then the second because nothing is left to close it. */
function escapeMoney(prose: string): string {
  return prose
    .split("\n")
    .map((line) => {
      let out = line;
      for (let i = 0; i < out.length; i++) {
        if (out[i] !== "$" || !/\d/.test(out[i + 1] ?? "")) continue;
        if (i > 0 && (out[i - 1] === "\\" || out[i - 1] === "$")) continue;
        if (isMoney(out, i)) {
          out = `${out.slice(0, i)}\\${out.slice(i)}`;
          i++;
        } else {
          // A real expression: skip past its closing `$` so it is not read again.
          i = out.indexOf("$", i + 1);
        }
      }
      return out;
    })
    .join("\n");
}

/** Source ranges of every code and math node, in document order. */
function verbatimRanges(source: string, withMath = true): Array<[number, number]> {
  const tree = fromMarkdown(source, {
    extensions: withMath ? [gfm(), math()] : [gfm()],
    mdastExtensions: withMath ? [gfmFromMarkdown(), mathFromMarkdown()] : [gfmFromMarkdown()],
  }) as Node;
  const ranges: Array<[number, number]> = [];
  const walk = (node: Node) => {
    const start = node.position?.start.offset;
    const end = node.position?.end.offset;
    if (VERBATIM.has(node.type) && start !== undefined && end !== undefined) {
      ranges.push([start, end]);
      return;
    }
    node.children?.forEach(walk);
  };
  walk(tree);
  return ranges;
}

/**
 * Rewrites LaTeX's `\(x\)` and `\[x\]` delimiters to the `$x$` and `$$x$$` remark-math parses,
 * along with the other forms in `MATH`, and escapes a `$` that starts a dollar amount.
 *
 * Models emit this pair constantly — it is what LaTeX itself prescribes — and without this an
 * otherwise correct derivation arrives with `\(2\times2\)` sitting in the prose as literal
 * backslashes.
 *
 * It has to happen here, on the source, rather than as a plugin over the parsed tree: `\(` is a
 * CommonMark escape for a literal paren, so by the time any plugin runs the backslashes are
 * gone and `(x)` is indistinguishable from ordinary parentheses. Converting to `$` rather than
 * to some sentinel of our own matters for the same reason in reverse — remark-math parses the
 * body with its own micromark extension, so `a_1` inside stays a subscript instead of being
 * read as Markdown emphasis.
 *
 * Where code is, the parser decides (S53): four spaces of indentation are a code block after a
 * blank line and ordinary continuation text inside a list item, which no pattern can tell
 * apart. Text with no delimiter is returned without parsing.
 */
export function normaliseLatexDelimiters(source: string): string {
  // Currency first, and against a parse that does not know about math: once `$5 and $` has
  // been read as an expression it is a verbatim range the rewrite below may not touch.
  if (MONEY.test(source)) source = outsideCode(source, verbatimRanges(source, false), escapeMoney);
  if (!MAYBE_MATH.test(source)) return source;
  return outsideCode(source, verbatimRanges(source), rewrite);
}

function outsideCode(
  source: string,
  ranges: Array<[number, number]>,
  edit: (prose: string) => string,
): string {
  let out = "";
  let cut = 0;
  for (const [start, end] of ranges) {
    out += edit(source.slice(cut, start)) + source.slice(start, end);
    cut = end;
  }
  return out + edit(source.slice(cut));
}
