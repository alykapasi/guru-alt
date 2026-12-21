import { Check, Minus, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useWhy } from "../../api/hooks";
import type { components } from "../../api/schema";
import {
  bandPercent,
  confidenceWords,
  MASTERED_REASON,
  STANDING_LABEL,
  standingOf,
} from "../../lib/mastery";
import { MathText } from "../content/MathText";
import { RichText } from "../content/RichText";
import { MasteryEvidence } from "../dashboard/MasteryEvidence";
import { TestOut } from "../lessons/TestOut";
import { StandingBadge } from "../StandingBadge";
import type { WebNode } from "./web";

type Why = components["schemas"]["KCWhyRead"];
type Attempt = Why["attempts"][number];
type Inferred = Why["inferred"][number];

const day = (at: string) =>
  new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

const percent = (share: number) => `${Math.round(share * 100)}%`;

function AttemptRow({ attempt }: { attempt: Attempt }) {
  const [Icon, said, tone] =
    attempt.correct === null
      ? [Minus, "You rated this yourself", "text-base-content/70"]
      : attempt.correct
        ? [Check, "Right", "text-success"]
        : [X, "Not quite", "text-warning"];
  return (
    <li className="flex flex-col gap-1">
      <p className="text-caption flex flex-wrap items-center gap-x-2">
        <span className={`inline-flex items-center gap-1 ${tone}`}>
          <Icon size={14} aria-hidden /> {said}
        </span>
        <span className="text-base-content/70">
          {day(attempt.at)}
          {attempt.correct !== null && (attempt.unaided ? ", on your own" : ", with help")}
        </span>
      </p>
      {attempt.question && (
        <div className="text-caption text-base-content/80">
          <RichText content={attempt.question} />
        </div>
      )}
      {attempt.answer && (
        <blockquote className="text-caption border-base-300 border-l-2 pl-3 whitespace-pre-wrap">
          <MathText>{attempt.answer}</MathText>
        </blockquote>
      )}
      {attempt.cause && <p className="text-caption text-base-content/70">Why: {attempt.cause}</p>}
    </li>
  );
}

function InferredRow({ inferred }: { inferred: Inferred }) {
  const name = <MathText>{inferred.source_name ?? "a removed idea"}</MathText>;
  return (
    <li className="text-caption text-base-content/80">
      {inferred.kind === "linked" ? (
        <>
          Carried over from {name}, starting this at {percent(inferred.after)}.
        </>
      ) : (
        <>
          Your answer on {name} went {inferred.kind === "answered_well" ? "well" : "badly"}, which
          moved this from {percent(inferred.before ?? 0.5)} to {percent(inferred.after)}.
        </>
      )}{" "}
      <span className="text-base-content/70">{day(inferred.at)}</span>
    </li>
  );
}

/** Why one idea stands where it does, and what to do about it. Every line is a stored answer or a
 * number worked out from them; nothing here is written by a model. */
export function WhyPanel({
  node,
  nodes,
  subjectId,
  isGoal,
  onSelect,
  onGoal,
}: {
  node: WebNode;
  nodes: WebNode[];
  subjectId: string;
  isGoal: boolean;
  onSelect: (id: string) => void;
  onGoal: () => void;
}) {
  const { data: why, isError } = useWhy(subjectId, node.kc_id);
  // A test-out under way stays on screen: its last answer can change what is offered next.
  const [testing, setTesting] = useState(false);
  const standing = standingOf(node);
  const band = bandPercent(node);
  const reason = node.status_reason ?? (standing === "solid" ? MASTERED_REASON : null);
  const uncertainty = node.assessed
    ? node.uncertainty
    : (node.combined_uncertainty ?? node.uncertainty);
  const rests = nodes.filter((n) => why?.prerequisites.includes(n.kc_id));

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto p-5">
      <div className="flex flex-col items-start gap-2">
        <h3 className="text-h3">
          <MathText>{node.kc_name}</MathText>
        </h3>
        <StandingBadge standing={standing} />
        {reason && reason !== `${STANDING_LABEL[standing]}.` && (
          <p className="text-body">{reason}</p>
        )}
        {band && (
          <p className="text-caption text-base-content/70">
            Likely score on an average question: {band[0]}–{band[1]}%,{" "}
            {confidenceWords(uncertainty)}.
          </p>
        )}
        <div className="[&_p]:pl-0">
          <MasteryEvidence kc={node} />
        </div>
      </div>

      {isError && (
        <p role="alert" className="text-caption text-error">
          Couldn't load the evidence behind this. Try choosing it again.
        </p>
      )}
      {!why && !isError && <p className="text-caption text-base-content/70">Loading…</p>}
      {why && (
        <>
          {/* An idea from another subject is worked on there. */}
          {!node.other_subject && (testing || why.next_action === "test_out") && (
            <div className="[&>*]:pl-0">
              <TestOut kcId={node.kc_id} subjectId={subjectId} onStart={() => setTesting(true)} />
            </div>
          )}
          {!node.other_subject && !testing && why.next_action === "review" && (
            <Link
              to={`/app/lessons?subject=${subjectId}`}
              className="btn btn-outline btn-xs self-start"
            >
              Review
            </Link>
          )}

          <section className="flex flex-col gap-3">
            <h4 className="text-body font-semibold">Your answers</h4>
            {why.attempts.length === 0 ? (
              <p className="text-caption text-base-content/70">None on this idea yet.</p>
            ) : (
              <>
                <p className="text-caption text-base-content/70">
                  {why.last_unaided_success_at
                    ? `Last right on your own: ${day(why.last_unaided_success_at)}.`
                    : "Not yet right on your own."}
                </p>
                <ul className="flex flex-col gap-4">
                  {why.attempts.map((a, i) => (
                    <AttemptRow key={`${a.at}-${i}`} attempt={a} />
                  ))}
                </ul>
                {why.total_attempts > why.attempts.length && (
                  <p className="text-caption text-base-content/70">
                    and {why.total_attempts - why.attempts.length} earlier
                  </p>
                )}
              </>
            )}
          </section>

          {why.inferred.length > 0 && (
            <section className="flex flex-col gap-2">
              <h4 className="text-body font-semibold">Guessed from other answers</h4>
              <ul className="flex flex-col gap-2">
                {why.inferred.map((i, n) => (
                  <InferredRow key={`${i.at}-${n}`} inferred={i} />
                ))}
              </ul>
            </section>
          )}

          {rests.length > 0 && (
            <section className="flex flex-col gap-2">
              <h4 className="text-body font-semibold">Builds on</h4>
              <ul className="flex flex-col gap-1">
                {rests.map((n) => (
                  <li key={n.kc_id}>
                    <button
                      type="button"
                      onClick={() => onSelect(n.kc_id)}
                      className="rounded-field hover:bg-base-200 flex w-full flex-wrap items-center justify-between gap-2 py-1 text-left"
                    >
                      <span className="text-caption">
                        <MathText>{n.kc_name}</MathText>
                      </span>
                      <StandingBadge standing={standingOf(n)} />
                    </button>
                  </li>
                ))}
              </ul>
              {!isGoal && (
                <button type="button" className="btn btn-ghost btn-xs self-start" onClick={onGoal}>
                  Show everything this needs
                </button>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
