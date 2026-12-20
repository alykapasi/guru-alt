import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { AlertCircle, Check, Loader } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useCreateConversation } from "../api/hooks";
import { useCommitSubject, useGenerateCurriculum, useGoalSession } from "../api/onboarding";
import { GoalStep } from "../components/subject-wizard/GoalStep";
import { FocusBar } from "../components/lessons/FocusBar";

/** Goals a newcomer can start from with one click. Broad on purpose: the goal gate narrows
 * whichever one they pick into something specific. */
const IDEAS = [
  "Statistics for my job",
  "Linear algebra",
  "Python for data analysis",
  "How the economy works",
];

const STAGES = [
  { key: "map", label: "Mapping out the subject" },
  { key: "plan", label: "Choosing where to start" },
  { key: "lesson", label: "Opening your first lesson" },
] as const;

type Stage = (typeof STAGES)[number]["key"];

/** The way in for a new learner (Stage C): say what you want to learn, then go straight into a
 * first short lesson on it. The lesson is the onboarding; it notices how the learner learns as
 * they go and offers that back as settings at the end (`?first=1` on the session). The full
 * subject wizard, with materials and a curriculum review, stays for later subjects. */
export function Welcome() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: sessionId } = useGoalSession();
  const generate = useGenerateCurriculum();
  const commit = useCommitSubject();
  const createConversation = useCreateConversation();
  const [goal, setGoal] = useState<string | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  // What is already built, so Try again resumes rather than creating the subject twice.
  const made = useRef<{ subjectId?: string; name?: string; planned?: boolean }>({});

  // Setup outlives the page when the learner leaves. What it built is kept, and Today offers it,
  // but they are not pulled back into a lesson they walked away from.
  const here = useRef(true);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);

  const build = useCallback(
    async (agreed: string) => {
      setFailed(null);
      try {
        if (!made.current.subjectId) {
          setStage("map");
          const proposal = await generate.mutateAsync({ goal: agreed, sourceIds: null });
          const subject = await commit.mutateAsync({
            subject_name: proposal.subject_name,
            subject_description: proposal.subject_description || null,
            topics: proposal.topics,
            source_ids: null,
            proposal_id: proposal.proposal_id,
          });
          made.current = { subjectId: subject.id, name: proposal.subject_name };
        }
        const subjectId = made.current.subjectId!;
        if (!made.current.planned) {
          setStage("plan");
          const { error } = await api.POST("/api/v1/subjects/{subject_id}/lesson-plan", {
            params: { path: { subject_id: subjectId } },
            body: { goal: agreed },
          });
          if (error) throw error;
          made.current.planned = true;
          void queryClient.invalidateQueries({ queryKey: ["lesson-plan", subjectId] });
        }
        if (!here.current) return;
        setStage("lesson");
        const conversation = await createConversation.mutateAsync({
          subject_id: subjectId,
          kind: "session",
          title: `First lesson: ${made.current.name}`,
        });
        if (here.current) navigate(`/app/lessons/session/${conversation.id}?first=1`);
      } catch (err) {
        const status = (err as { status?: number }).status;
        setFailed(
          status === 409
            ? "You already have a subject with that name. Start it from Today instead."
            : "Something went wrong setting up your lesson. Try again.",
        );
      }
    },
    [generate, commit, createConversation, navigate, queryClient],
  );

  const onGoalCommitted = useCallback(
    (agreed: string) => {
      setGoal(agreed);
      void build(agreed);
    },
    [build],
  );

  const at = stage ? STAGES.findIndex((s) => s.key === stage) : -1;

  return (
    <>
      <FocusBar
        title="Welcome to Guru"
        exitTo="/app/lessons"
        steps={["Your goal", "First lesson", "Your settings"]}
        current={goal ? 1 : 0}
      />
      <main
        id="main"
        tabIndex={-1}
        className="bg-base-100 flex-1 overflow-y-auto px-4 py-10 outline-none sm:px-6 sm:py-16"
      >
        <div className="mx-auto flex w-full max-w-2xl flex-col gap-8">
          {goal === null ? (
            <GoalStep
              sessionId={sessionId}
              onGoalCommitted={onGoalCommitted}
              title={
                <>
                  What do you want to <span className="hl">learn</span>?
                </>
              }
              intro="Say it in your own words. Guru will sharpen it with you, then teach you the first piece of it straight away."
              suggestions={IDEAS}
            />
          ) : (
            <section aria-label="Setting up your first lesson" className="flex flex-col gap-6">
              <p className="text-eyebrow text-primary">Your goal</p>
              <h1 className="text-h1 -mt-4">{goal}</h1>
              <ol className="flex flex-col gap-3">
                {STAGES.map((s, i) => {
                  const done = i < at;
                  const now = i === at && !failed;
                  return (
                    <li
                      key={s.key}
                      className={`text-body flex items-center gap-3 ${
                        done || now ? "" : "text-base-content/70"
                      }`}
                    >
                      <span className="grid size-6 place-items-center">
                        {done ? (
                          <Check size={18} className="text-primary" aria-hidden />
                        ) : now ? (
                          <Loader size={18} className="text-primary animate-spin" aria-hidden />
                        ) : (
                          <span className="bg-base-300 size-2 rounded-full" aria-hidden />
                        )}
                      </span>
                      {s.label}
                      {done && <span className="sr-only"> (done)</span>}
                    </li>
                  );
                })}
              </ol>
              {failed && (
                <div
                  role="alert"
                  className="border-error rounded-box flex items-start gap-3 border p-4"
                >
                  <AlertCircle size={18} className="text-error mt-0.5 shrink-0" aria-hidden />
                  <div className="flex flex-col gap-3">
                    <p className="text-body">{failed}</p>
                    <button
                      type="button"
                      className="btn btn-primary w-fit"
                      onClick={() => void build(goal)}
                    >
                      Try again
                    </button>
                  </div>
                </div>
              )}
            </section>
          )}
        </div>
      </main>
    </>
  );
}
