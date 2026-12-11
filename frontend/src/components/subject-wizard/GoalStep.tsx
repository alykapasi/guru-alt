import { useState, useEffect, type ReactNode } from "react";
import { Send, Sprout, AlertCircle } from "lucide-react";
import { useGoalRefinement } from "../../api/onboarding";

export interface GoalStepProps {
  /** Undefined while the server-issued session id is still in flight. */
  sessionId: string | undefined;
  onGoalCommitted: (goal: string) => void;
  /** The page's own heading and lead, when it is not the subject wizard's. */
  title?: ReactNode;
  intro?: ReactNode;
  /** Goals to start from with one click, offered until there is a proposal. */
  suggestions?: string[];
}

export function GoalStep({
  sessionId,
  onGoalCommitted,
  title,
  intro,
  suggestions = [],
}: GoalStepProps) {
  const { proposal, committedGoal, isStreaming, error, tokens, send } =
    useGoalRefinement(sessionId);
  const [input, setInput] = useState("");

  // Watch committedGoal and trigger callback
  useEffect(() => {
    if (committedGoal) {
      onGoalCommitted(committedGoal);
    }
  }, [committedGoal, onGoalCommitted]);

  async function handleSend() {
    if (!input.trim() || isStreaming) return;
    await send(input, false);
    setInput("");
  }

  async function handleLooksGood() {
    if (!proposal || isStreaming) return;
    await send("", true);
  }

  function handleKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  return (
    <div className="flex w-full flex-col gap-6">
      <div className="flex flex-col gap-2">
        <h1 className={title ? "text-display" : "text-h1"}>
          {title ?? (
            <>
              What's your learning <span className="hl">goal</span>?
            </>
          )}
        </h1>
        <p className="text-body text-base-content/70">
          {intro ??
            "Say it in your own words. Guru will suggest a sharper version, and you can keep changing it until it is what you mean."}
        </p>
      </div>

      <div className="flex flex-col gap-4">
        {/* Proposal from the LLM */}
        {proposal && (
          <div className="bg-base-100 border-base-300/70 shadow-sheet rounded-box animate-enter relative mt-2 border px-5 pt-6 pb-5">
            <span
              aria-hidden
              className="bg-primary text-primary-content ring-base-100 absolute -top-3 left-5 grid size-6 place-items-center rounded-full ring-4"
            >
              <Sprout size={13} />
            </span>
            <p className="text-body whitespace-pre-wrap">
              {proposal}
              {isStreaming && <span className="animate-pulse">▍</span>}
            </p>
          </div>
        )}

        {/* Streaming tokens */}
        {isStreaming && tokens && !proposal && (
          <div className="bg-base-100 border-base-300/70 shadow-sheet rounded-box animate-enter relative mt-2 border px-5 pt-6 pb-5">
            <span
              aria-hidden
              className="bg-primary text-primary-content ring-base-100 absolute -top-3 left-5 grid size-6 place-items-center rounded-full ring-4"
            >
              <Sprout size={13} />
            </span>
            <p className="text-body whitespace-pre-wrap">
              {tokens}
              <span className="animate-pulse">▍</span>
            </p>
          </div>
        )}

        {/* Error state */}
        {error && (
          <div className="flex items-start gap-3 rounded-box border border-error bg-error/5 p-4">
            <AlertCircle size={16} className="text-error shrink-0 mt-0.5" />
            <div className="flex flex-col gap-2">
              <p className="text-caption text-error">{error}</p>
              <button
                onClick={() => handleSend()}
                disabled={isStreaming || !sessionId}
                className="btn btn-error btn-xs w-fit"
              >
                Try again
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Input and controls */}
      <div className="flex flex-col gap-3">
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          aria-label="Your goal"
          // Once there is a proposal the box is for refining it, not starting over.
          placeholder={
            proposal
              ? "Or say what to change…"
              : "E.g., 'Learn Python for data analysis' or 'Improve my algebra skills'…"
          }
          className="textarea text-body bg-base-100 w-full resize-none"
          rows={3}
          disabled={isStreaming || !!committedGoal || !sessionId}
        />

        {suggestions.length > 0 && !proposal && !isStreaming && (
          <div role="group" aria-label="Ideas to start from" className="flex flex-wrap gap-2">
            {suggestions.map((idea) => (
              <button
                key={idea}
                type="button"
                disabled={!sessionId}
                onClick={() => void send(idea, false)}
                className="btn btn-sm btn-outline border-base-300 hover:border-primary rounded-full font-semibold"
              >
                {idea}
              </button>
            ))}
          </div>
        )}

        <div className="flex justify-end">
          <div className="flex gap-3">
            {proposal && !committedGoal && (
              <button
                onClick={handleLooksGood}
                disabled={isStreaming || !proposal || !sessionId}
                className="btn btn-primary"
              >
                Looks good
              </button>
            )}

            {!committedGoal && (
              <button
                onClick={handleSend}
                disabled={!input.trim() || isStreaming || !sessionId}
                className="btn btn-outline btn-primary gap-1"
              >
                <Send size={16} />
                Send
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
