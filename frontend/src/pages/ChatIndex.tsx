import { useState } from "react";
import { Navigate } from "react-router-dom";
import { useConversations, useSubjects } from "../api/hooks";
import { WaysIn } from "../components/chat/WaysIn";

/** Bare /app/chat — resumes the most recent chat, or shows an empty prompt if the learner has
 * none yet. Conversations come back newest-first; a practice session is the Lessons page's, so
 * the Chat tab never opens one. */
export function ChatIndex() {
  const { data: conversations, isLoading } = useConversations();
  const { data: subjects } = useSubjects();
  // The chat being opened joins the list before its page is reached. Resuming it from here would
  // drop the way in that was chosen.
  const [opening, setOpening] = useState(false);

  if (isLoading) {
    return (
      <main
        id="main"
        tabIndex={-1}
        className="outline-none flex flex-1 items-center justify-center"
      >
        <p className="text-caption text-base-content/70">Loading…</p>
      </main>
    );
  }

  const latest = conversations?.find((c) => c.kind === "chat");
  if (latest && !opening) {
    return <Navigate to={`/app/chat/${latest.id}`} replace />;
  }

  return (
    <main
      id="main"
      tabIndex={-1}
      className="flex flex-1 items-center justify-center px-6 outline-none"
    >
      <div className="flex max-w-2xl flex-col gap-5">
        <h1 className="text-h1">
          Ask <span className="hl">anything</span>
        </h1>
        <p className="text-body text-base-content/70">
          Start a conversation to begin, or choose a way in. Chat is for questions outside a lesson:
          Guru answers from your subject&apos;s materials when it has them, and says when it
          doesn&apos;t.
        </p>
        <WaysIn subjectId={subjects?.[0]?.id} onOpening={() => setOpening(true)} />
      </div>
    </main>
  );
}
