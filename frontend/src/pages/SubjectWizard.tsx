import { useState } from "react";
import { AlertCircle, Loader } from "lucide-react";
import { GoalStep } from "../components/subject-wizard/GoalStep";
import { ReviewStep } from "../components/subject-wizard/ReviewStep";
import { CommitStep } from "../components/subject-wizard/CommitStep";
import type { CurriculumProposal } from "../api/onboarding";
import { useGenerateCurriculum, useGoalSession } from "../api/onboarding";

type WizardStep = "goal" | "review" | "commit";

const STEPS: { key: WizardStep; label: string }[] = [
  { key: "goal", label: "Goal" },
  { key: "review", label: "Review" },
  { key: "commit", label: "Create" },
];

/** A new subject starts from a goal alone (W6): agree the goal, look over the map Guru drew for
 * it, create it. Limiting it to the learner's own files is an offer on the review step. */
export function SubjectWizard() {
  const [step, setStep] = useState<WizardStep>("goal");
  const [materials, setMaterials] = useState<string[]>([]);
  const { data: sessionId } = useGoalSession();
  const [goal, setGoal] = useState("");
  const [curriculum, setCurriculum] = useState<CurriculumProposal | null>(null);
  const generate = useGenerateCurriculum();

  function handleGoalCommitted(g: string) {
    setGoal(g);
    setStep("review");
    build(g);
  }

  function build(g: string) {
    generate.mutate({ goal: g, sourceIds: null }, { onSuccess: setCurriculum });
  }

  const reached = STEPS.findIndex((s) => s.key === step);

  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-8">
      {/* Where the learner is: the same spine a lesson uses, so setting up a subject reads
          as the first steps of learning it rather than a form. */}
      <ol aria-label="Steps" className="flex w-full max-w-md gap-2">
        {STEPS.map((s, i) => (
          <li
            key={s.key}
            aria-current={i === reached ? "step" : undefined}
            className="flex min-w-0 flex-1 flex-col gap-1.5"
          >
            <span
              aria-hidden
              className={`h-1.5 rounded-full ${
                i < reached ? "bg-primary" : i === reached ? "bg-accent" : "bg-base-300"
              }`}
            />
            <span
              className={`text-caption truncate ${
                i === reached ? "text-base-content font-semibold" : "text-base-content/70"
              }`}
            >
              {s.label}
            </span>
          </li>
        ))}
      </ol>

      {/* Step Content */}
      {step === "goal" && (
        <GoalStep
          // Undefined until the server issues it; GoalStep waits rather than sending.
          sessionId={sessionId}
          onGoalCommitted={handleGoalCommitted}
        />
      )}

      {step === "review" && !curriculum && (
        <div role="status" className="flex w-full flex-col items-center gap-4 py-16">
          {generate.isError ? (
            <>
              <p className="text-body text-error flex items-center gap-2">
                <AlertCircle size={16} className="shrink-0" aria-hidden />
                Couldn't map this out.
              </p>
              <button type="button" className="btn btn-primary" onClick={() => build(goal)}>
                Try again
              </button>
            </>
          ) : (
            <>
              <Loader className="text-primary animate-spin" size={32} aria-hidden />
              <p className="text-body text-base-content/70">Mapping out what to learn…</p>
            </>
          )}
        </div>
      )}

      {step === "review" && curriculum && (
        <ReviewStep
          curriculum={curriculum}
          goal={goal}
          sourceIds={materials}
          onSourceIdsChange={setMaterials}
          onChange={setCurriculum}
          onNext={() => setStep("commit")}
        />
      )}

      {step === "commit" && curriculum && (
        <CommitStep
          curriculum={curriculum}
          sourceIds={materials}
          onBack={() => setStep("review")}
        />
      )}
    </div>
  );
}
