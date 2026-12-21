import { useState } from "react";
import { useAnswerTestOut, useTestOutQuestion } from "../../api/hooks";
import { RichText } from "../content/RichText";
import { AnswerForm } from "./AnswerForm";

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
  // Made with the question, not the click, so sending the same answer again is graded once.
  const [attemptId, setAttemptId] = useState("");

  const asked = question.data;
  const result = answer.data?.test_out;
  const failed = question.isError || answer.isError;

  function ask() {
    onStart();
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
      ) : (
        // Keyed by question, so the next one starts with an empty box.
        <AnswerForm
          key={asked.item.id}
          item={asked.item}
          pending={answer.isPending}
          onAnswer={send}
        />
      )}
      {failed && (
        <p role="alert" className="text-caption text-error">
          That didn't go through. Try again.
        </p>
      )}
    </section>
  );
}
