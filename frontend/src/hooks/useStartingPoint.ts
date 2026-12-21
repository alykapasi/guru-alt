import { useCallback, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { components } from "../api/schema";

type Asked = components["schemas"]["StartingPointRead"];
type Submit = components["schemas"]["StartingPointSubmit"];
type Action = Submit["action"];

/** What each choice adds to the transcript, shown at once while the server works on it. */
const SAID: Partial<Record<Action, string>> = {
  unknown: "I don't know this yet.",
  beginning: "Start from the beginning.",
};

/** Finding where to start in a new subject, one question at a time (W7). `act("open")` picks up
 * whatever question is waiting; when the server has nothing left to ask, `onReady` opens the
 * lesson. The questions and answers are ordinary messages, so a reload loses nothing. */
export function useStartingPoint(conversationId: string | undefined, onReady: () => void) {
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [running, setRunning] = useState(false);
  const [saying, setSaying] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The request that failed, kept whole: its attempt id makes sending it again safe.
  const [failed, setFailed] = useState<Submit | null>(null);
  const busy = useRef(false);

  const submit = useCallback(
    async (body: Submit) => {
      if (!conversationId || busy.current) return;
      busy.current = true;
      setRunning(true);
      setSaying(body.action === "answer" ? (body.text ?? "") : (SAID[body.action] ?? null));
      setError(null);
      setFailed(null);
      let next: Asked | undefined;
      try {
        const { data } = await api.POST("/api/v1/conversations/{conversation_id}/starting-point", {
          params: { path: { conversation_id: conversationId } },
          body,
        });
        next = data;
      } catch {
        next = undefined;
      }
      if (next) {
        // The phase before the transcript: messages under a stale phase read as a finished round.
        await queryClient.invalidateQueries({ queryKey: ["conversations"] });
        await queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
        setAsked(next);
      } else {
        setError("That didn't go through. Try again.");
        setFailed(body);
      }
      busy.current = false;
      setSaying(null);
      setRunning(false);
      if (next && !next.item) onReady();
    },
    [conversationId, onReady, queryClient],
  );

  const act = useCallback(
    (action: Action, text = "") =>
      void submit({ action, text, attempt_id: action === "open" ? null : crypto.randomUUID() }),
    [submit],
  );

  return {
    /** The question waiting for an answer, if there is one. */
    asked: asked?.item ? asked : null,
    running,
    saying,
    error,
    act,
    retry: useCallback(() => (failed ? void submit(failed) : undefined), [failed, submit]),
  };
}
