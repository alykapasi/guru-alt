import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { useChatConversation } from "../hooks/useChatConversation";
import { useKC, usePracticeAction } from "../api/hooks";
import { MessageList } from "../components/chat/MessageList";
import { Composer } from "../components/chat/Composer";
import { ItemPanel } from "../components/lessons/ItemPanel";
import { CitationPane } from "../components/chat/CitationPane";
import { PracticeControls } from "../components/chat/PracticeControls";
import { PracticePausedStrip } from "../components/chat/PracticePausedStrip";
import { RATINGS } from "../lib/flashcardRatings";
import type { CheckResult, Citation } from "../api/sse";
import { TurnError } from "../components/chat/TurnError";
import { QuestionCard } from "../components/lessons/QuestionCard";
import { FocusBar } from "../components/lessons/FocusBar";
import { BLOCK_LABEL, parseLiveBlocks, type LessonBlock } from "../components/lessons/lessonBlocks";
import { SidePanel } from "../components/layout/SidePanel";
import { useMediaQuery, WIDE_QUERY } from "../hooks/useMediaQuery";
import { LiveAnnouncer } from "../components/LiveAnnouncer";
import { useTurnAnnouncement } from "../hooks/useTurnAnnouncement";

/** What the session sends to start itself. It is the page's doing, not the learner's, so it is
 * not shown back to them as something they said. */
export const SESSION_OPENER = "Let's begin.";

const PRACTICE_ENDED_NOTICE = "That question no longer fits your plan, so practice ended.";

/** A guided-practice session: the workflow-mode chat transcript plus a persistent side panel
 * for the item being practiced (see docs/ROADMAP.md Phase 7's design brief). Reuses the same
 * conversation/SSE machinery as the plain chat page — a session is just a conversation whose
 * turns are always sent with mode "workflow". */
export function Session() {
  const { conversationId } = useParams<{ conversationId: string }>();
  const {
    messages,
    isLoadingMessages,
    hasEarlierMessages,
    isLoadingEarlier,
    loadEarlierMessages,
    pending,
    error,
    canRetry,
    retryAfter,
    retry,
    item,
    sessionDetail,
    awaitingReply,
    practicePaused,
    practiceEnded,
    applyPracticeState,
    conversation,
    send,
  } = useChatConversation(conversationId);
  const practiceAction = usePracticeAction(conversationId);
  const hasStartedRef = useRef(false);
  const [citation, setCitation] = useState<Citation | null>(null);
  const wide = useMediaQuery(WIDE_QUERY);
  const [questionOpen, setQuestionOpen] = useState(false);
  // Set only when a resume finds the paused question has gone stale (S52) — the one way
  // practice can end outside the workflow's own mastered/capped outcomes. Local, not derived
  // from `sessionDetail`: the strip that shows it must keep showing it after the phase has
  // already moved back to "chatting".
  const [endedNotice, setEndedNotice] = useState<string | null>(null);
  // A skip ends the session the same way mastered/capped do (composer disabled, controls
  // gone), but leaves no `sessionDetail` a DETAIL_COPY lookup would recognize — it is neither
  // an outcome nor an error, just the learner choosing not to answer.
  const [skipped, setSkipped] = useState(false);
  // Focus mode reveals the lesson a block at a time (docs/DESIGN.md "Lesson focus mode").
  const [shown, setShown] = useState(1);

  useEffect(() => {
    if (isLoadingMessages || pending || hasStartedRef.current) return;
    if (messages.length === 0) {
      hasStartedRef.current = true;
      send(SESSION_OPENER, { mode: "workflow" });
    }
  }, [isLoadingMessages, messages.length, pending, send]);

  // "practice" is mid-session (the learner should keep answering); "mastered"/"capped" are the
  // two ways a workflow run ends on its own (see app/services/workflow.py::run_workflow_turn);
  // a stale resume and an explicit skip are the two the learner's own controls can cause (S52).
  const ended =
    sessionDetail === "mastered" ||
    sessionDetail === "capped" ||
    endedNotice !== null ||
    skipped ||
    // What the server recorded, so a finished round reopened later is still finished.
    !!practiceEnded;
  const practiceBusy = practiceAction.isPending || !!pending;

  // A flashcard's rating rides the same turn request every other reply does (ChatTurnRequest.
  // rating) — no second request path. `content` still carries the label so the transcript
  // reads as what the learner did, rather than a bare digit nobody typed.
  //
  // Which is also why the buttons go dead while a turn is in flight: `send` early-returns on
  // `pending` (useChatConversation), so a click landing then is silently dropped — the same
  // reason the Composer is disabled, and the same treatment.
  function handleRate(rating: number) {
    const label = RATINGS.find((r) => r.value === rating)?.label ?? String(rating);
    void send(label, { mode: "workflow", rating });
  }

  function handlePause() {
    practiceAction.mutate("pause");
  }

  // A resume that finds the question gone is not an error (S52): the plan moved on, or the
  // learner mastered it elsewhere, while the pause held. Either way there is nothing left to
  // hand back, so the session ends the same as a skip would, but says why.
  function handleResume() {
    practiceAction.mutate("resume", {
      onSuccess: (state) => {
        if (state.ended) setEndedNotice(PRACTICE_ENDED_NOTICE);
        applyPracticeState(state);
      },
    });
  }

  function handleSkip() {
    practiceAction.mutate("skip", {
      onSuccess: (state) => {
        setSkipped(true);
        applyPracticeState(state);
      },
    });
  }

  // The persisted transcript is refetched before `pending` clears (useChatConversation), so
  // when the turn ends the newest message is this turn's, and its grade is this answer's.
  const newest = messages.length ? messages[messages.length - 1] : null;
  const grade = (newest?.check_result ?? null) as CheckResult | null;
  const notice = endedNotice ?? (practicePaused ? "Practice paused" : null);
  const announcement = useTurnAnnouncement(!!pending, error, grade, notice);
  const { data: kc } = useKC(item?.kcs[0]?.kc_id);
  const title = kc?.name ?? conversation?.title?.replace(/^Practice:\s*/, "") ?? "Practice";
  const exitTo = conversation?.subject_id
    ? `/app/lessons?subject=${conversation.subject_id}`
    : "/app/lessons";
  // The round's lesson: stored once its turn ends, read from the stream until then. One per
  // session — the round opens with it, and every later turn is feedback.
  const lessonAt = messages.findIndex((m) => m.role === "assistant" && m.blocks?.length);
  const blocks: LessonBlock[] =
    lessonAt >= 0
      ? ((messages[lessonAt].blocks ?? []) as LessonBlock[])
      : pending
        ? parseLiveBlocks(pending.assistantText)
        : [];
  // Anything said after the lesson means the learner has moved on to answering it.
  const answered =
    lessonAt >= 0 && (messages.slice(lessonAt + 1).some((m) => m.role === "user") || !!pending);
  const gated = blocks.length > 0 && !answered && !ended;
  const checkAt = blocks.findIndex((b) => b.kind === "check");
  // The question waits in the lesson until the learner reaches it, so the card beside it does
  // not give it away early.
  const questionHeld = gated && checkAt >= 0 && shown <= checkAt;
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
      : item
        ? 1
        : 0;
  const shownMessages =
    messages[0]?.role === "user" && messages[0].content === SESSION_OPENER
      ? messages.slice(1)
      : messages;

  const itemPanel = (
    <ItemPanel
      item={item}
      detail={sessionDetail}
      onRate={handleRate}
      finished={ended}
      subjectId={conversation?.subject_id ?? null}
      // While paused a rating would go to the tutor, not the grader (spec §4.2), so the
      // learner must go back to the question before rating it.
      ratingDisabled={!!pending || practicePaused}
      questionHeld={questionHeld}
    />
  );

  return (
    <>
      <FocusBar title={title} exitTo={exitTo} steps={spine} current={step} />
      <div className="flex min-h-0 min-w-0 flex-1">
        <main
          id="main"
          tabIndex={-1}
          className="bg-base-100 flex min-h-0 min-w-0 flex-1 flex-col outline-none"
        >
          <LiveAnnouncer message={announcement} />
          {isLoadingMessages ? (
            <div className="flex flex-1 items-center justify-center">
              <p className="text-caption text-base-content/70">Loading session…</p>
            </div>
          ) : (
            <MessageList
              messages={shownMessages}
              pending={pending}
              hideUserContent={SESSION_OPENER}
              lessonShown={gated ? shown : undefined}
              goal={null}
              awaitingGoalAccept={false}
              onAcceptGoal={() => {}}
              onCitationClick={setCitation}
              hasEarlier={hasEarlierMessages}
              isLoadingEarlier={isLoadingEarlier}
              onLoadEarlier={loadEarlierMessages}
            />
          )}
          {error && (
            <TurnError
              error={error}
              canRetry={canRetry}
              retryAfter={retryAfter}
              onRetry={() => void retry()}
            />
          )}
          {endedNotice ? (
            <PracticePausedStrip onResume={handleResume} onSkip={handleSkip} notice={endedNotice} />
          ) : practicePaused ? (
            <PracticePausedStrip
              onResume={handleResume}
              onSkip={handleSkip}
              disabled={practiceBusy}
            />
          ) : (
            awaitingReply &&
            !ended && (
              <PracticeControls onPause={handlePause} onSkip={handleSkip} disabled={practiceBusy} />
            )
          )}
          {gated && shown < blocks.length && (
            <div className="mx-auto flex w-full max-w-3xl items-center justify-between gap-4 px-4 pb-3 sm:px-6">
              <p className="text-caption text-base-content/70">
                Step {shown} of {blocks.length}
              </p>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setShown((n) => n + 1)}
              >
                Continue
              </button>
            </div>
          )}
          {!wide && !questionHeld && (
            <QuestionCard item={item} onShow={() => setQuestionOpen(true)} />
          )}
          <Composer
            disabled={!!pending || ended}
            onSend={(content) => send(content, { mode: "workflow" })}
            fixedMode="workflow"
            placeholder={practicePaused ? "Ask anything…" : "Your answer…"}
          />
        </main>
        {/* Evidence stacks above the question rather than replacing it: a learner opening a
          citation is checking a source *in order to answer*, so hiding the item they are
          answering to show it would defeat the click. On a narrow screen each is its own
          sheet, and the citation's opens over the question's (S53). */}
        {wide ? (
          <aside
            aria-label="Practice question"
            className="border-base-300 bg-base-200 flex w-96 shrink-0 flex-col border-l"
          >
            {citation && <CitationPane citation={citation} onClose={() => setCitation(null)} />}
            {itemPanel}
          </aside>
        ) : (
          <>
            <SidePanel
              open={questionOpen}
              onClose={() => setQuestionOpen(false)}
              side="right"
              label="Practice question"
              width="w-80"
            >
              {itemPanel}
            </SidePanel>
            <SidePanel
              open={citation !== null}
              onClose={() => setCitation(null)}
              side="right"
              label="Source"
              width="w-80"
              showClose={false}
            >
              {citation && <CitationPane citation={citation} onClose={() => setCitation(null)} />}
            </SidePanel>
          </>
        )}
      </div>
    </>
  );
}
