import { useState } from "react";

const key = (what: string) => `guru:first:${what}`;

/** Whether `where` is the first place in this browser that `what` has appeared (W9): Guru
 * explains a thing beside its first appearance and nowhere after. It is tied to the place, not
 * the moment, so a reload or a second render does not make the explanation vanish. */
export function useFirstTime(what: string, where: string | null | undefined): boolean {
  const [at, setAt] = useState<{ where: string; first: boolean } | null>(null);
  if (!where) return false;
  if (at?.where === where) return at.first;
  let first = false;
  try {
    const seen = localStorage.getItem(key(what));
    if (seen === null) localStorage.setItem(key(what), where);
    first = seen === null || seen === where;
  } catch {
    // Storage refused: an explanation that would show every time is worse than none.
  }
  setAt({ where, first });
  return first;
}
