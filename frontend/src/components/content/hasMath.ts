/** Whether a short piece of text holds an equation, rather than a price: `$$…$$`, `\(…\)`,
 * `\[…\]`, a single symbol, or `$…$` around something only maths would write. */
export function hasMath(text: string): boolean {
  return /\$\$|\\[([]|\$\d*[A-Za-z]\$|\$[^$\n]*[\\^_=][^$\n]*\$/.test(text);
}
