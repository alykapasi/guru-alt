import { useState } from "react";
import { useAnswerTestOut, useTestOutQuestion } from "../../api/hooks";
import { RichText } from "../content/RichText";

/** Offered where the learner seems to know a component already (W5, W7): up to three questions,
 * answered without help. It can be ignored; a miss costs nothing but Guru's estimate. */
export function TestOut({
  kcId,
  subjectId,
  onStart,
}: {
  kcId: string;
  subjectId: string;
  onStart: () => void;
}) {
  const question = useTestOutQuestion(kcId);
  const answer = useAnswerTestOut(subjectId);
  const [text, setText] = useState("");
  // Made with the question, not the click, so sending the same answer again is graded once.
  const [attemptId, setAttemptId] = useState("");

  const asked = question.data;
  const result = answer.data?.test_out;
  const failed = question.isError || answer.isError;
  const choices = (asked?.item.presentation as { choices?: string[] } | null | undefined)?.choices;

  function ask() {
    onStart();
    setText("");
    setAttemptId(crypto.randomUUID());
    answer.reset();
    question.mutate();
  }
  function send(response: Record<string, unknown>) {
    if (asked) answer.mutate({ itemId: asked.item.id, response, attemptId });
  }

  if (!asked) {
    return (
      <div className="flex items-center gap-3 pl-9">
        <button
          type="button"
          className="btn btn-outline btn-xs"
          disabled={question.isPending}
          onClick={ask}
        >
          {question.isPending ? "Writing a question…" : "Test out"}
        </button>
        {failed && (
          <p role="alert" className="text-caption text-error">
            Couldn't make a question. Try again.
          </p>
        )}
      </div>
    );
  }

  return (
    <section aria-label="Test out" className="flex flex-col gap-3 py-2 pl-9">
      <p className="text-caption text-base-content/70">
        Question {asked.passes + 1} of {asked.steps}, without hints
      </p>
      <RichText content={asked.item.stem} />
      {result ? (
        <div className="flex flex-wrap items-center gap-3" role="status">
          <p className="text-body">{result.message}</p>
          {result.outcome === "continue" && (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={question.isPending}
              onClick={ask}
            >
              Next question
            </button>
          )}
        </div>
      ) : choices ? (
        <div className="flex flex-col items-start gap-2">
          {choices.map((choice, i) => (
            <button
              key={i}
              type="button"
              className="btn btn-outline btn-sm h-auto py-2 text-left"
              disabled={answer.isPending}
              onClick={() => send({ choice: i })}
            >
              {choice}
            </button>
          ))}
        </div>
      ) : (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            send({ text: text.trim() });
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
            className="btn btn-primary btn-sm w-fit"
            disabled={!text.trim() || answer.isPending}
          >
            {answer.isPending ? "Marking…" : "Check answer"}
          </button>
        </form>
      )}
      {failed && (
        <p role="alert" className="text-caption text-error">
          That didn't go through. Try again.
        </p>
      )}
    </section>
  );
}
