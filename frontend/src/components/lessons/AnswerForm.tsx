import { useState } from "react";
import type { components } from "../../api/schema";
import { RichText } from "../content/RichText";

type Item = components["schemas"]["ItemRead"];

/** Answering one question outside a lesson: its choices, or a box to write in. */
export function AnswerForm({
  item,
  pending,
  onAnswer,
  quiet = false,
}: {
  item: Item;
  pending: boolean;
  onAnswer: (response: Record<string, unknown>) => void;
  /** Beside something else that is the page's main action, so its button does not compete. */
  quiet?: boolean;
}) {
  const [text, setText] = useState("");
  const choices = (item.presentation as { choices?: string[] } | null | undefined)?.choices;
  if (choices) {
    return (
      <div className="flex flex-col items-start gap-2">
        {choices.map((choice, i) => (
          <button
            key={i}
            type="button"
            className="btn btn-outline btn-sm h-auto py-2 text-left"
            disabled={pending}
            onClick={() => onAnswer({ choice: i })}
          >
            <RichText content={choice} />
          </button>
        ))}
      </div>
    );
  }
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        onAnswer({ text: text.trim() });
      }}
    >
      <textarea
        aria-label="Your answer"
        className="textarea text-body w-full"
        rows={3}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <button
        type="submit"
        className={`btn btn-sm w-fit ${quiet ? "btn-outline" : "btn-primary"}`}
        disabled={!text.trim() || pending}
      >
        {pending ? "Marking…" : "Check answer"}
      </button>
    </form>
  );
}
