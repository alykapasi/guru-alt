import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useParams, useSearchParams } from "react-router-dom";
import { useChatConversation } from "../hooks/useChatConversation";
import { useArchive, usePracticeAction } from "../api/hooks";
import { MessageList } from "../components/chat/MessageList";
import { Composer } from "../components/chat/Composer";
import { CitationPane } from "../components/chat/CitationPane";
import { PracticeControls } from "../components/chat/PracticeControls";
import { PracticePausedStrip } from "../components/chat/PracticePausedStrip";
import type { Citation, Door } from "../api/sse";
import { Doors } from "../components/chat/Doors";
import { asDoor, DOOR_OPENERS, DOOR_PROMPTS } from "../components/chat/doorCopy";
import { TurnError } from "../components/chat/TurnError";
import { SidePanel } from "../components/layout/SidePanel";
import { LiveAnnouncer } from "../components/LiveAnnouncer";
import { useTurnAnnouncement } from "../hooks/useTurnAnnouncement";

export function Chat() {
  const { conversationId } = useParams<{ conversationId: string }>();
  const {
    conversation,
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
    awaitingGoalAccept,
    awaitingReply,
    practicePaused,
    applyPracticeState,
    send,
    stop,
  } = useChatConversation(conversationId);
  const practiceAction = usePracticeAction(conversationId);
  const unarchive = useArchive("conversation");
  const practiceBusy = practiceAction.isPending || !!pending;
  // A chat with nothing in it offers ways to begin (W9). Today can have chosen one already.
  const [params] = useSearchParams();
  const [door, setDoor] = useState<Door | null>(() => asDoor(params.get("door")));
  const empty = !isLoadingMessages && messages.length === 0 && !pending;
  const begun = useRef(false);
  const begin = useCallback(
    (chosen: Door) => {
      setDoor(chosen);
      const opening = DOOR_OPENERS[chosen];
      if (opening) void send(opening, { mode: "chat", door: chosen });
    },
    [send],
  );
  useEffect(() => {
    if (!empty || !door || !conversation || begun.current) return;
    begun.current = true;
    begin(door);
  }, [empty, door, conversation, begin]);
  const [citation, setCitation] = useState<Citation | null>(null);
  const announcement = useTurnAnnouncement(!!pending, error);

  // A tutor check (S15) is already conversational — declining it is just another message, and
  // only Skip is offered here; Pause is a guided-practice-session concept (see Session.tsx).
  function handleSkip() {
    practiceAction.mutate("skip", { onSuccess: applyPracticeState });
  }

  function handleResume() {
    practiceAction.mutate("resume", { onSuccess: applyPracticeState });
  }

  // A session conversation's paused workflow reply must never be shown behind the plain
  // chat gate (e.g. a stale bookmark or the browser back button landing here directly).
  if (conversation?.kind === "session") {
    return <Navigate to={`/app/lessons/session/${conversation.id}`} replace />;
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <main
        id="main"
        tabIndex={-1}
        className="bg-base-200 flex min-h-0 min-w-0 flex-1 flex-col outline-none"
      >
        <LiveAnnouncer message={announcement} />
        {isLoadingMessages ? (
          <div className="flex flex-1 items-center justify-center">
            <p className="text-caption text-base-content/70">Loading conversation…</p>
          </div>
        ) : empty && !error && !conversation?.archived_at ? (
          <div className="flex min-h-0 flex-1 flex-col justify-end overflow-y-auto px-4 py-8 sm:px-6">
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-5">
              <h1 className="text-h1">Where shall we start?</h1>
              <Doors
                chosen={door}
                marked={!!conversation?.subject_id}
                onPick={(d) => {
                  begun.current = true;
                  begin(d);
                }}
              />
            </div>
          </div>
        ) : (
          <MessageList
            messages={messages}
            pending={pending}
            goal={conversation?.goal}
            awaitingGoalAccept={awaitingGoalAccept}
            onAcceptGoal={() =>
              send("Sounds good, let's get started.", { mode: "chat", satisfied: true })
            }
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
        {conversation?.archived_at ? (
          // Read-only until unarchived (S61): the server refuses a message here with 409.
          <div className="border-base-300 mx-auto flex w-full max-w-3xl items-center gap-3 border-t px-6 py-4">
            <p className="text-body text-base-content/70">This conversation is archived.</p>
            <button
              type="button"
              className="btn btn-sm"
              disabled={unarchive.isPending}
              onClick={() => unarchive.mutate({ id: conversation.id, archived: false })}
            >
              Unarchive to continue
            </button>
          </div>
        ) : (
          <>
            {practicePaused ? (
              <PracticePausedStrip
                onResume={handleResume}
                onSkip={handleSkip}
                disabled={practiceBusy}
              />
            ) : (
              awaitingReply && <PracticeControls onSkip={handleSkip} disabled={practiceBusy} />
            )}
            <Composer
              focus={empty && door !== null}
              placeholder={(empty && door && DOOR_PROMPTS[door]) || undefined}
              disabled={!!pending}
              streaming={!!pending}
              onStop={stop}
              onSend={(content, mode) =>
                send(content, { mode, door: (empty && mode === "chat" && door) || undefined })
              }
            />
          </>
        )}
      </main>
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
    </div>
  );
}
