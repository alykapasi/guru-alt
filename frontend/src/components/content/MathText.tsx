import { RichText } from "./RichText";
import { hasMath } from "./hasMath";

/** A name or a short sentence that may hold an equation (W9): an idea's name, a grader's remark.
 * Most hold none, and those stay the plain text they are. */
export function MathText({ children }: { children: string }) {
  return hasMath(children) ? <RichText content={children} inline /> : <>{children}</>;
}
