import { createContext } from "react";
import type { LessonBlock } from "./lessonBlocks";

/** What the page around a lesson asks of it: blocks to leave out for now (a learner who chose to
 * try first does not see the worked example until they have answered), and a callback when a
 * held-back step is opened, which the first lesson reads as asking for a hint. */
export interface LessonView {
  skip?: LessonBlock["kind"][];
  onRevealStep?: () => void;
}

export const LessonViewContext = createContext<LessonView>({});
