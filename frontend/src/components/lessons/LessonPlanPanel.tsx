import { useState } from "react";
import { Play } from "lucide-react";
import {
  useDecideDetour,
  useGenerateLessonPlan,
  useKC,
  useLessonPlan,
  usePlacementPrompt,
  useStartFromBeginning,
  useSubmitPlacement,
} from "../../api/hooks";
import type { components } from "../../api/schema";
import { GoalStatusBar } from "./GoalStatusBar";
import { LessonStepRow } from "./LessonStepRow";
import { useStartPractice } from "../../hooks/useStartPractice";
import { useStandings } from "../../hooks/useStandings";

type PlacementResult = components["schemas"]["PlacementResultRead"];

/** Shown once per subject, before a lesson plan exists. Placement is optional — it just seeds
 * better initial per-KC levels — so "Generate lesson plan" is always available even if the
 * learner skips straight past it. */
function NoPlanCard({ subjectId }: { subjectId: string }) {
  const [placementOpen, setPlacementOpen] = useState(false);
  const [placementResult, setPlacementResult] = useState<PlacementResult | null>(null);
  const { data: prompt } = usePlacementPrompt(placementOpen ? subjectId : undefined);
  const [background, setBackground] = useState("");
  const submitPlacement = useSubmitPlacement(subjectId);
  const [goal, setGoal] = useState("");
  const generatePlan = useGenerateLessonPlan(subjectId);

  function submitBackground() {
    submitPlacement.mutate(background, { onSuccess: setPlacementResult });
  }

  return (
    <div className="border-base-300 flex flex-col gap-5 rounded-box border p-6">
      <p className="text-body text-base-content/70">No lesson plan yet for this subject.</p>

      {placementResult ? (
        <p className="text-caption text-primary">
          Thanks — we've set initial levels for {placementResult.seeded.length} knowledge component
          {placementResult.seeded.length === 1 ? "" : "s"} based on your background.
        </p>
      ) : placementOpen ? (
        <div className="flex flex-col gap-2">
          <p className="text-caption text-base-content/70">
            {prompt?.question ?? "Tell us about your background with this subject."}
          </p>
          <textarea
            value={background}
            onChange={(e) => setBackground(e.target.value)}
            rows={3}
            placeholder="I've worked through…"
            className="textarea text-body"
          />
          <button
            onClick={submitBackground}
            disabled={!background.trim() || submitPlacement.isPending}
            className="btn btn-outline btn-sm w-fit"
          >
            Submit background
          </button>
        </div>
      ) : (
        <button
          onClick={() => setPlacementOpen(true)}
          className="text-caption text-primary w-fit hover:underline"
        >
          Tell us your background first — optional, helps the plan start at the right level
        </button>
      )}

      <div className="flex items-center gap-2">
        <input
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
          placeholder="What do you want to focus on? (optional)"
          className="input text-body flex-1"
        />
        <button
          onClick={() => generatePlan.mutate(goal.trim() || null)}
          disabled={generatePlan.isPending}
          className="btn btn-primary btn-sm shrink-0"
        >
          Generate lesson plan
        </button>
      </div>
    </div>
  );
}

export function LessonPlanPanel({
  subjectId,
  subjectName,
}: {
  subjectId: string;
  /** The goal line is left out when it only repeats this — a subject is usually named after it. */
  subjectName?: string;
}) {
  const { data: plan, isLoading } = useLessonPlan(subjectId);
  const decideDetour = useDecideDetour(subjectId);
  const fromBeginning = useStartFromBeginning(subjectId);
  const activeStep = plan?.steps.find((s) => s.status === "active");
  const standings = useStandings(subjectId);
  const { data: activeKC } = useKC(activeStep?.kc_id);
  const practice = useStartPractice(subjectId, activeKC?.name);

  if (isLoading) {
    return <p className="text-caption text-base-content/70">Loading plan…</p>;
  }
  if (!plan) {
    return <NoPlanCard subjectId={subjectId} />;
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between gap-4">
        <p className="text-caption text-base-content/70">
          {plan.goal
            ? plan.goal.trim().toLowerCase() === subjectName?.trim().toLowerCase()
              ? ""
              : `Goal: ${plan.goal}`
            : "No specific goal set."}
        </p>
        {activeStep ? (
          <button
            onClick={practice.start}
            disabled={practice.pending}
            className="btn btn-primary shrink-0"
          >
            <Play size={14} />
            Start practice
          </button>
        ) : (
          <p className="text-caption text-base-content/70 shrink-0">
            Nothing due right now — nice work.
          </p>
        )}
      </div>
      {plan.steps.some((s) => s.passed_over === "placed") && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <p className="text-caption text-base-content/70">
            Your plan starts where your first answers pointed.
          </p>
          <button
            type="button"
            className="btn btn-ghost btn-xs"
            disabled={fromBeginning.isPending}
            onClick={() => fromBeginning.mutate()}
          >
            Start from the beginning
          </button>
        </div>
      )}
      <GoalStatusBar status={plan.goal_status} deferredCount={plan.deferred_kc_count} />
      <div className="flex flex-col gap-1">
        {plan.steps.map((step) =>
          step.step_type === "detour" ? (
            <LessonStepRow
              key={step.order}
              step={step}
              standing={standings.get(step.kc_id)}
              onDecide={(decision) => decideDetour.mutate({ prereqKcId: step.kc_id, decision })}
              deciding={decideDetour.isPending}
            />
          ) : (
            <LessonStepRow // By component for a new step, so a test-out open in it survives the plan reordering.
              key={step.step_type === "new" ? step.kc_id : step.order}
              step={step}
              standing={standings.get(step.kc_id)}
              subjectId={subjectId}
            />
          ),
        )}
      </div>
    </div>
  );
}
