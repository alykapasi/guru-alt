import type { components } from "../../api/schema";
import type { PendingTurn } from "../../hooks/useChatConversation";
import { BLOCK_LABEL, parseLiveBlocks, type LessonBlock } from "./parseBlocks";

type Message = components["schemas"]["MessageRead"];

/** Where a practice session's learner is in its lesson, read from the transcript. */
export interface LessonProgress {
  /** The reply now streaming opens the round, so it is read as a lesson while it arrives. */
  opening: boolean;
  blocks: LessonBlock[];
  /** The learner has said something since the lesson, so they are answering it. */
  answered: boolean;
  /** The lesson is revealed a block at a time: it is on screen, unanswered and still running. */
  gated: boolean;
  /** Where the lesson's question is, or -1 when it has none. */
  checkAt: number;
  /** The question card is held back until the learner reaches the question in the lesson. */
  questionHeld: boolean;
  /** The steps the focus bar shows, and which one the learner is on. */
  spine: string[];
  step: number;
}

export function lessonProgress({
  messages,
  pending,
  shown,
  ended,
  hasItem,
}: {
  messages: Message[];
  pending: PendingTurn | null;
  /** How many blocks focus mode has revealed. */
  shown: number;
  ended: boolean;
  hasItem: boolean;
}): LessonProgress {
  // The server stores blocks only for the turn that opens the round, so only that one is read
  // as a lesson while it streams: the first thing the tutor says here.
  const opening = !!pending && !messages.some((m) => m.role === "assistant");
  // The round's lesson: stored once its turn ends, read from the stream until then. One per
  // session — the round opens with it, and every later turn is feedback.
  const lessonAt = messages.findIndex((m) => m.role === "assistant" && m.blocks?.length);
  const blocks: LessonBlock[] =
    lessonAt >= 0
      ? ((messages[lessonAt].blocks ?? []) as LessonBlock[])
      : opening
        ? parseLiveBlocks(pending.assistantText)
        : [];
  // Anything said after the lesson means the learner has moved on to answering it.
  const answered =
    lessonAt >= 0 && (messages.slice(lessonAt + 1).some((m) => m.role === "user") || !!pending);
  const gated = blocks.length > 0 && !answered && !ended;
  const checkAt = blocks.findIndex((b) => b.kind === "check");
  const spine = blocks.length
    ? [...blocks.map((b) => BLOCK_LABEL[b.kind]), "Result"]
    : ["Question", "Your answer", "Result"];
  // Where the learner is: the block on screen, their answer, then the result.
  const step = ended
    ? spine.length - 1
    : blocks.length
      ? answered
        ? Math.max(checkAt, 0)
        : Math.min(shown, blocks.length) - 1
      : hasItem
        ? 1
        : 0;
  return {
    opening,
    blocks,
    answered,
    gated,
    checkAt,
    // The question waits in the lesson until the learner reaches it, so the card beside it does
    // not give it away early.
    questionHeld: gated && checkAt >= 0 && shown <= checkAt,
    spine,
    step,
  };
}
