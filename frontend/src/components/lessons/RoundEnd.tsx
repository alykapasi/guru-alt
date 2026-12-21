import { Link, useNavigate } from "react-router-dom";
import { CircleCheck, NotebookPen, RotateCcw, Sprout } from "lucide-react";
import { useCreateConversation, useLessonPlan } from "../../api/hooks";

// The workflow's "mastered" detail means this one item was graded correct, ending the round
// early (see app/agent/workflow.py's route_after_respond) — it is NOT the same as the lesson
// plan's KC-level mastery (app/services/lesson_plan.py's ability/uncertainty thresholds, which
// need accumulated evidence across items). Copy here must stay honest about that distinction.
const DETAIL_COPY: Record<string, { label: string; icon: typeof Sprout }> = {
  mastered: { label: "Correct — nice work!", icon: Sprout },
  reported: { label: "Noted, and not counted as shown", icon: NotebookPen },
  capped: { label: "Good effort — we'll revisit this soon", icon: RotateCcw },
};

/** How a round ended and the one thing to do next (W9): the next question in the same subject when
 * one is due, so practice continues from here, and the plan when none is. Beside the transcript
 * on a wide screen; on a narrow one it takes the composer's place, where a hidden panel would
 * leave the learner with nothing to press. */
export function RoundEnd({
  detail,
  subjectId,
}: {
  detail: string | null;
  subjectId: string | null;
}) {
  const outcome = detail ? DETAIL_COPY[detail] : undefined;
  const { data: plan, isLoading } = useLessonPlan(subjectId ?? undefined);
  const create = useCreateConversation();
  const navigate = useNavigate();
  const due = subjectId !== null && (plan?.steps.some((s) => s.status === "active") ?? false);
  const settled = subjectId === null || !isLoading;
  const Icon = outcome?.icon ?? CircleCheck;

  return (
    <section
      aria-label="What's next"
      className={`rounded-box flex flex-col gap-3 border p-5 ${
        detail === "mastered"
          ? "bg-base-100 border-success/50 border-l-success border-l-4"
          : "bg-base-100 border-base-300"
      }`}
    >
      <p
        className={`text-body flex items-center gap-2 font-semibold ${
          detail === "mastered" ? "text-success" : ""
        }`}
      >
        <Icon size={18} aria-hidden />
        {outcome ? outcome.label : "This round is finished."}
      </p>
      {due && (
        <button
          type="button"
          className="btn btn-primary"
          disabled={create.isPending}
          onClick={() =>
            create.mutate(
              { subject_id: subjectId, kind: "session", title: "Practice" },
              { onSuccess: (created) => navigate(`/app/lessons/session/${created.id}`) },
            )
          }
        >
          Next question
        </button>
      )}
      {settled && !due && subjectId !== null && (
        <p className="text-caption text-base-content/70">Nothing else is due right now.</p>
      )}
      <Link
        to={subjectId ? `/app/lessons?subject=${subjectId}` : "/app/lessons"}
        className={`btn ${settled && !due ? "btn-primary" : "btn-ghost"}`}
      >
        Back to lesson plan
      </Link>
    </section>
  );
}
