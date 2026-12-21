import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { useChatConversation } from "../hooks/useChatConversation";
import { useKC, usePracticeAction, useStateClaim } from "../api/hooks";
import { MessageList } from "../components/chat/MessageList";
import { Composer } from "../components/chat/Composer";
import { ItemPanel } from "../components/lessons/ItemPanel";
import { CitationPane } from "../components/chat/CitationPane";
import { PracticeControls } from "../components/chat/PracticeControls";
import { PracticePausedStrip } from "../components/chat/PracticePausedStrip";
import { PERFORMANCE_RATINGS, RATINGS } from "../lib/flashcardRatings";
import type { CheckResult, Citation, ItemEvent } from "../api/sse";
import { TurnError } from "../components/chat/TurnError";
import { QuestionCard } from "../components/lessons/QuestionCard";
import { RoundEnd } from "../components/lessons/RoundEnd";
import { FocusBar } from "../components/lessons/FocusBar";
import { lessonProgress } from "../components/lessons/lessonProgress";
import { LessonViewContext } from "../components/lessons/lessonView";
import { NoticedNote } from "../components/lessons/NoticedNote";
import { useFirstLessonSession } from "../components/lessons/firstLesson";
import { useStartingPoint } from "../hooks/useStartingPoint";
import { StartingPointControls } from "../components/lessons/StartingPointControls";
import { FirstLessonFork } from "../components/lessons/FirstLessonFork";
import { FirstTimeNote } from "../components/FirstTimeNote";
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

  // A new subject opens by finding where to start (W7); otherwise the lesson opens at once. The
  // server decides which. A reload part-way through picks up the question that was left.
  const openLesson = useCallback(() => void send(SESSION_OPENER, { mode: "workflow" }), [send]);
  const start = useStartingPoint(conversationId, openLesson);
  const { act: actOnStart } = start;
  const findingStart = conversation?.phase === "finding_start";
  // Not once the lesson is streaming: the phase only moves on when that turn ends.
  const finding = !pending && (findingStart || start.running || start.asked !== null);

  useEffect(() => {
    if (isLoadingMessages || pending || hasStartedRef.current) return;
    if (messages.length === 0 || findingStart) {
      hasStartedRef.current = true;
      actOnStart("open");
    }
  }, [isLoadingMessages, messages.length, pending, findingStart, actOnStart]);

  // "practice" is mid-session (the learner should keep answering); "mastered"/"capped" are the
  // two ways a workflow run ends on its own (see app/services/workflow.py::run_workflow_turn);
  // a stale resume and an explicit skip are the two the learner's own controls can cause (S52).
  const ended =
    !finding &&
    (sessionDetail === "mastered" ||
      sessionDetail === "capped" ||
      sessionDetail === "reported" ||
      endedNotice !== null ||
      skipped ||
      // What the server recorded, so a finished round reopened later is still finished.
      !!practiceEnded);
  // A task to do rather than a question to answer (W8): words are talk about it, not an answer.
  const performing = !finding && item?.item_type === "performance";
  const practiceBusy = practiceAction.isPending || !!pending;

  // A flashcard's rating rides the same turn request every other reply does (ChatTurnRequest.
  // rating) — no second request path. `content` still carries the label so the transcript
  // reads as what the learner did, rather than a bare digit nobody typed.
  //
  // Which is also why the buttons go dead while a turn is in flight: `send` early-returns on
  // `pending` (useChatConversation), so a click landing then is silently dropped — the same
  // reason the Composer is disabled, and the same treatment.
  function handleRate(rating: number) {
    const labels = performing ? PERFORMANCE_RATINGS : RATINGS;
    const label = labels.find((r) => r.value === rating)?.label ?? String(rating);
    if (performing) setQuestionOpen(false);
    void send(label, { mode: "workflow", rating });
  }

  // Photos answer a hands-on task the same way (W8). On a narrow screen the sheet closes, so
  // the learner sees what the photo showed as it arrives.
  function handlePhotos(photoIds: string[]) {
    setQuestionOpen(false);
    const said = photoIds.length > 1 ? "Here are my photos." : "Here's my photo.";
    void send(said, { mode: "workflow", photoIds });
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
  const question = finding ? (start.asked?.item ?? null) : null;
  const notice =
    question && start.asked
      ? `Question ${start.asked.number}: ${question.stem}`
      : (endedNotice ?? (practicePaused ? "Practice paused" : null));
  const announcement = useTurnAnnouncement(!!pending, error, grade, notice);
  const { data: kc } = useKC(finding ? undefined : item?.kcs[0]?.kc_id);
  const title = kc?.name ?? conversation?.title?.replace(/^Practice:\s*/, "") ?? "Practice";
  const exitTo = conversation?.subject_id
    ? `/app/lessons?subject=${conversation.subject_id}`
    : "/app/lessons";
  // The lesson begins at the opener; what comes before it is the questions that found where.
  const openedAt = messages.findIndex((m) => m.role === "user" && m.content === SESSION_OPENER);
  const { opening, blocks, answered, gated, checkAt, questionHeld, spine, step } = lessonProgress({
    messages: openedAt >= 0 ? messages.slice(openedAt + 1) : findingStart ? [] : messages,
    pending,
    shown,
    ended,
    hasItem: !!item,
  });
  // A task is not given away by being seen early, and somebody back from the kitchen to a
  // reloaded page should find it rather than the lesson's first block (W8).
  const held = questionHeld && !performing;
  const firstLesson = useFirstLessonSession(first ? conversationId : undefined, {
    gated,
    answered,
  });
  const claim = useStateClaim();
  // The fork a first lesson offers after its idea: see it worked, or have a go.
  const fork = first && gated && shown === 1 && blocks[1]?.kind === "example" && checkAt > 1;
  // The note is wrapped up once the first answer has been marked.
  const marked =
    messages.some((m) => (m.check_result as CheckResult | null)?.recorded ?? !!m.check_result) ||
    ended;
  const noticedNote = first ? (
    <NoticedNote
      noticed={firstLesson.noticed}
      closed={firstLesson.closed}
      review={marked}
      planHref={exitTo}
      onClose={firstLesson.close}
    />
  ) : null;
  const shownMessages = messages.filter((_, i) => i !== openedAt);

  const itemPanel = (
    <ItemPanel
      item={finding ? (question as ItemEvent | null) : item}
      detail={finding ? null : sessionDetail}
      onRate={handleRate}
      onSendPhotos={handlePhotos}
      finished={ended}
      subjectId={conversation?.subject_id ?? null}
      // While paused a rating would go to the tutor, not the grader (spec §4.2), so the
      // learner must go back to the question before rating it.
      ratingDisabled={!!pending || practicePaused}
      questionHeld={held}
    />
  );

  return (
    <>
      <FocusBar
        title={title}
        exitTo={exitTo}
        steps={finding ? ["Where to start", "Your lesson", "Result"] : spine}
        current={finding ? 0 : step}
      />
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
            <LessonViewContext.Provider value={firstLesson.lessonView}>
              <MessageList
                messages={shownMessages}
                pending={
                  start.saying !== null
                    ? { userContent: start.saying, assistantText: "", toolCalls: [] }
                    : pending
                }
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
          {start.error && (
            <TurnError error={start.error} canRetry retryAfter={null} onRetry={start.retry} />
          )}
          {(finding ? start.asked : awaitingReply && !answered && !held && !ended && !pending) && (
            <div className="mx-auto w-full max-w-3xl px-4 pb-3 sm:px-6">
              <FirstTimeNote what="your-turn" where={conversationId}>
                Your turn. Your answers are how Guru finds out what you know, so a wrong one is
                useful too: it shows what to teach next.
              </FirstTimeNote>
            </div>
          )}
          {finding && start.asked && (
            <StartingPointControls
              number={start.asked.number}
              max={start.asked.max_questions}
              disabled={start.running}
              onUnknown={() => start.act("unknown")}
              onBeginning={() => start.act("beginning")}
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
            <FirstLessonFork
              pitch={firstLesson.noticed.explanation_level}
              total={blocks.length}
              onPitch={(level) => firstLesson.notice("explanation_level", level)}
              onTryFirst={() => {
                firstLesson.notice("guidance", "exploration");
                claim.mutate("i_lead");
                setShown(checkAt + 1);
              }}
              onExample={() => {
                firstLesson.notice("guidance", "guided");
                claim.mutate("guru_leads");
                setShown(2);
              }}
            />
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
          {!wide && !held && !ended && (
            <QuestionCard
              item={finding ? (question as ItemEvent | null) : item}
              onShow={() => setQuestionOpen(true)}
            />
          )}
          {/* A finished round takes no more answers, so what comes next stands where the answer
              box was. On a wide screen the panel beside the transcript carries it. */}
          {ended && !wide && (
            <div className="px-4 pb-4 sm:px-6">
              <RoundEnd detail={sessionDetail} subjectId={conversation?.subject_id ?? null} />
            </div>
          )}
          {!ended && (
            <Composer
              disabled={!!pending || start.running || (finding && !start.asked)}
              onSend={(content) =>
                finding ? start.act("answer", content) : void send(content, { mode: "workflow" })
              }
              fixedMode="workflow"
              placeholder={
                practicePaused
                  ? "Ask anything…"
                  : performing
                    ? "Ask about the task…"
                    : "Your answer…"
              }
            />
          )}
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
