import { useEffect, useRef, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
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
import { BLOCK_LABEL, parseLiveBlocks, type LessonBlock } from "../components/lessons/parseBlocks";
import { LessonViewContext, type LessonView } from "../components/lessons/lessonView";
import { NoticedNote } from "../components/lessons/NoticedNote";
import { PITCH_CHOICES, useFirstLesson } from "../components/lessons/firstLesson";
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
  // The learner's first lesson is also their onboarding (Stage C): the page offers a few
  // choices a lesson would offer anyway, and notes what they say about how this learner learns.
  const [params] = useSearchParams();
  const first = params.get("first") === "1";
  const firstLesson = useFirstLesson(first ? conversationId : undefined);
  const { notice: noteChoice, noticeOnce } = firstLesson;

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
  // The server stores blocks only for the turn that opens the round, so only that one is read
  // as a lesson while it streams: the first thing the tutor says here.
  const opening = !!pending && !messages.some((m) => m.role === "assistant");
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
  // The question waits in the lesson until the learner reaches it, so the card beside it does
  // not give it away early.
  const questionHeld = gated && checkAt >= 0 && shown <= checkAt;
  // Trying first skips the worked example until the question is answered; it is there to read
  // afterwards, when it can be checked against what the learner did.
  const triedFirst = first && firstLesson.noticed.guidance === "exploration";
  const lessonView: LessonView = {
    skip: triedFirst && gated ? ["example"] : [],
    // Opening the held-back step before answering is asking for a hint; afterwards it is only
    // checking the answer.
    onRevealStep: first && gated ? () => noticeOnce("hints", "more") : undefined,
  };
  // The fork a first lesson offers after its idea: see it worked, or have a go.
  const fork = first && gated && shown === 1 && blocks[1]?.kind === "example" && checkAt > 1;
  // The note becomes the settings once the first answer has been marked.
  const marked = messages.some((m) => m.check_result) || ended;
  // Answering with the worked example on screen and its last step still closed is working it
  // out without the hint. A step opened first was noticed when it was opened.
  const sawExample = first && firstLesson.noticed.guidance === "guided";
  useEffect(() => {
    if (sawExample && answered) noticeOnce("hints", "fewer");
  }, [sawExample, answered, noticeOnce]);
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
  const noticedNote = first ? (
    <NoticedNote
      noticed={firstLesson.noticed}
      closed={firstLesson.closed}
      review={marked}
      planHref={exitTo}
      onClose={firstLesson.close}
    />
  ) : null;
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
            <LessonViewContext.Provider value={lessonView}>
              <MessageList
                messages={shownMessages}
                pending={pending}
                hideUserContent={SESSION_OPENER}
                lessonShown={gated ? shown : undefined}
                pendingIsLesson={opening}
                goal={null}
                awaitingGoalAccept={false}
                onAcceptGoal={() => {}}
                onCitationClick={setCitation}
                hasEarlier={hasEarlierMessages}
                isLoadingEarlier={isLoadingEarlier}
                onLoadEarlier={loadEarlierMessages}
                // On a wide screen the note is in the margin; on a narrow one it closes the lesson.
                after={!wide && marked ? noticedNote : undefined}
              />
            </LessonViewContext.Provider>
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
          {fork ? (
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 pb-3 sm:px-6">
              {/* Optional: a lesson that asks nothing about itself would have to guess. */}
              <div
                role="group"
                aria-label="How was that pitched?"
                className="flex flex-wrap items-center gap-2"
              >
                <span className="text-caption text-base-content/70 mr-1">
                  How was that pitched?
                </span>
                {PITCH_CHOICES.map((c) => (
                  <button
                    key={c.level}
                    type="button"
                    aria-pressed={firstLesson.noticed.explanation_level === c.level}
                    onClick={() => noteChoice("explanation_level", c.level)}
                    className="btn btn-sm btn-outline border-base-300 aria-pressed:border-primary aria-pressed:bg-primary/10 rounded-full font-semibold"
                  >
                    {c.label}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-caption text-base-content/70">Step 1 of {blocks.length}</p>
                <div className="flex flex-wrap gap-3">
                  <button
                    type="button"
                    className="btn btn-outline"
                    onClick={() => {
                      noteChoice("guidance", "exploration");
                      setShown(checkAt + 1);
                    }}
                  >
                    Let me try first
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => {
                      noteChoice("guidance", "guided");
                      setShown(2);
                    }}
                  >
                    Show me an example
                  </button>
                </div>
              </div>
            </div>
          ) : (
            gated &&
            shown < blocks.length && (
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
            )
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
            {noticedNote && <div className="px-4 pt-5">{noticedNote}</div>}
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
