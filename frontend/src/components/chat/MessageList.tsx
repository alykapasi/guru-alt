import { useEffect, useRef, useState, type ReactNode } from "react";
import { MessageBlock } from "./MessageBlock";
import { ToolCallChip } from "./ToolCallChip";
import { CheckResultCard } from "./CheckResultCard";
import type { components } from "../../api/schema";
import type { CheckResult, Citation } from "../../api/sse";
import type { PendingTurn } from "../../hooks/useChatConversation";
import { visitToken } from "../../api/impersonation";
import { parseLiveBlocks, type LessonBlock } from "../lessons/parseBlocks";

type Message = components["schemas"]["MessageRead"];

export function MessageList({
  messages,
  pending,
  goal,
  awaitingGoalAccept,
  onAcceptGoal,
  onCitationClick,
  hasEarlier = false,
  isLoadingEarlier = false,
  onLoadEarlier,
  lessonShown,
  pendingIsLesson = false,
  hideUserContent,
  after,
}: {
  messages: Message[];
  pending: PendingTurn | null;
  goal: string | null | undefined;
  awaitingGoalAccept: boolean;
  onAcceptGoal: () => void;
  onCitationClick: (citation: Citation) => void;
  hasEarlier?: boolean;
  isLoadingEarlier?: boolean;
  onLoadEarlier?: () => void;
  /** Focus mode: how many of the lesson's blocks are revealed. Unset shows them all. */
  lessonShown?: number;
  /** The reply now streaming opens a practice round, so it is read as a lesson's blocks. Any
   * other reply is prose, whatever headings it happens to use. */
  pendingIsLesson?: boolean;
  /** A message the page sent on the learner's behalf (a session's opener), not shown back. */
  hideUserContent?: string;
  /** Shown at the end of the log, and scrolled to when it appears (the first lesson's
   * closing note on a narrow screen). */
  after?: ReactNode;
}) {
  // Parts opened while a reply was arriving stay open once it is saved, when the same reply is
  // drawn again as an ordinary message. A new turn starts folded.
  const [opened, setOpened] = useState(1);
  const [wasPending, setWasPending] = useState(!!pending);
  if (!!pending !== wasPending) {
    setWasPending(!!pending);
    if (pending) setOpened(1);
  }
  const logRef = useRef<HTMLDivElement>(null);

  // Keyed on the *newest* message, not on how many there are (S62). Loading earlier messages
  // grows the list from the top, and a length-keyed effect read that as new activity and threw
  // the reader back to the bottom — away from the thing they had just asked to see.
  const hasAfter = !!after;
  const newestId = messages.length ? messages[messages.length - 1].id : null;
  // The log scrolls its own box rather than calling scrollIntoView: in Chromium that also moves
  // where the next Tab starts, so a keyboard user's first Tab skipped the skip link (S53).
  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [newestId, pending?.assistantText, pending?.toolCalls.length, lessonShown, hasAfter]);

  return (
    <div
      ref={logRef}
      role="log"
      aria-live="off"
      aria-label="Conversation"
      tabIndex={0} // so a keyboard can scroll it when nothing inside takes focus
      className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 overflow-y-auto px-4 py-8 sm:px-6"
    >
      {goal && (
        <p className="text-caption text-base-content/80 flex items-baseline gap-2">
          <span className="text-eyebrow text-primary">Goal</span>
          <span>{goal}</span>
        </p>
      )}
      {hasEarlier && (
        <button
          type="button"
          onClick={onLoadEarlier}
          disabled={isLoadingEarlier}
          className="text-caption text-base-content/70 hover:bg-base-200 hover:text-base-content rounded-field mx-auto px-3 py-2 transition-colors disabled:opacity-50"
        >
          {isLoadingEarlier ? "Loading…" : "Load earlier messages"}
        </button>
      )}
      {messages.map((m) => (
        <div key={m.id} className="flex flex-col gap-3">
          <MessageBlock
            role={m.role}
            adminAttributed={Boolean(m.admin_actor_id || m.admin_action_id)}
            content={m.content}
            citations={m.citations as unknown as Citation[]}
            onCitationClick={onCitationClick}
            coverage={m.coverage}
            sourceCount={m.cited_source_count}
            interrupted={m.interrupted ?? null}
            blocks={(m.blocks as LessonBlock[] | null | undefined) ?? null}
            shownBlocks={lessonShown}
            shownParts={m.id === newestId ? opened : 1}
          />
          {/* Rendered from the transcript rather than from the stream, so it survives a
              reload and scrolls back with the conversation it belongs to. The turn that
              reported it is the turn it sits under. */}
          {m.check_result && (
            <CheckResultCard
              result={m.check_result as unknown as CheckResult}
              latest={m.id === newestId}
            />
          )}
        </div>
      ))}
      {pending && (
        <>
          {pending.userContent !== hideUserContent && (
            <MessageBlock
              role="user"
              content={pending.userContent}
              adminAttributed={Boolean(visitToken())}
            />
          )}
          {pending.toolCalls.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {pending.toolCalls.map((tool, i) => (
                <ToolCallChip key={i} tool={tool} />
              ))}
            </div>
          )}
          <MessageBlock
            role="assistant"
            content={pending.assistantText}
            streaming
            adminAttributed={Boolean(visitToken())}
            // Read as it arrives, so a lesson's blocks appear while they are being written.
            blocks={pendingIsLesson ? parseLiveBlocks(pending.assistantText) : null}
            shownBlocks={lessonShown}
            onShowParts={setOpened}
          />
        </>
      )}
      {awaitingGoalAccept && (
        <button onClick={onAcceptGoal} className="btn btn-primary animate-enter w-fit">
          Sounds good, let's start
        </button>
      )}
      {after}
    </div>
  );
}
