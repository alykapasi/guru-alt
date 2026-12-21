import { MathText } from "../components/content/MathText";
import { Link, useSearchParams } from "react-router-dom";
import { Play, Plus } from "lucide-react";
import {
  useKC,
  useLessonPlans,
  useReviewsDue,
  useSubjectMastery,
  useSubjects,
  useUpdateSourceSettings,
} from "../api/hooks";
import type { components } from "../api/schema";
import { PublishPanel } from "../components/PublishPanel";
import { LessonPlanPanel } from "../components/lessons/LessonPlanPanel";
import { useStartPractice } from "../hooks/useStartPractice";
import { CurriculumIssuesPanel } from "../components/lessons/CurriculumIssuesPanel";
import { ConnectionsPanel } from "../components/lessons/ConnectionsPanel";
import { SubjectMapPanel } from "../components/lessons/SubjectMapPanel";
import { SourceSettingsPanel } from "../components/lessons/SourceSettingsPanel";
import { PreferenceControls } from "../components/preferences/PreferenceControls";
import { Ring } from "../components/nav/Ring";
import { WaysIn } from "../components/chat/WaysIn";
import { initials, masteredShare } from "../lib/mastery";

type Subject = components["schemas"]["SubjectRead"];
type ReviewItem = components["schemas"]["ReviewItemRead"];

/** The owner's source switches for one subject (S26), wired to the API. */
function SubjectSources({ subject }: { subject: Subject }) {
  const update = useUpdateSourceSettings(subject.id);
  return (
    <SourceSettingsPanel
      includeUntagged={subject.include_untagged_sources ?? false}
      sourcesOnly={subject.sources_only ?? false}
      onChange={(patch) => update.mutate(patch)}
      disabled={update.isPending}
    />
  );
}

function SubjectRing({ subject, size }: { subject: Subject; size: number }) {
  const { data } = useSubjectMastery(subject.id);
  return (
    <Ring
      share={data ? masteredShare(data.topics) : 0}
      size={size}
      dashed={(data?.assessed_kcs ?? 0) === 0}
    >
      {initials(subject.name)}
    </Ring>
  );
}

/** One subject: its plan, links, issues and settings. Reached from its ring in the rail. */
function SubjectPage({ subject }: { subject: Subject }) {
  return (
    <div className="flex flex-col gap-8">
      <header className="flex items-center gap-5">
        <SubjectRing subject={subject} size={64} />
        <h1 className="text-h1 min-w-0 break-words">{subject.name}</h1>
      </header>
      <section className="bg-base-100 border-base-300 rounded-box border p-5 sm:p-6">
        <h2 className="text-h2 mb-4">Lesson plan</h2>
        <LessonPlanPanel key={subject.id} subjectId={subject.id} subjectName={subject.name} />
      </section>
      <SubjectMapPanel subjectId={subject.id} sourcesOnly={subject.sources_only ?? false} />
      {/* Every subject, not only owned ones — a curated subject can be linked too. */}
      <ConnectionsPanel key={`links-${subject.id}`} subjectId={subject.id} />
      {subject.owner_learner_id !== null && (
        <CurriculumIssuesPanel key={`issues-${subject.id}`} subjectId={subject.id} />
      )}
      {/* Set once and rarely revisited, so folded under the plan. Sources and sharing only on a
          subject that is the learner's own: a curated one is the shared library, which is
          nobody's to publish. */}
      <details
        key={`settings-${subject.id}`}
        className="bg-base-100 border-base-300 rounded-box border px-5 py-3"
      >
        <summary className="text-body cursor-pointer font-semibold">Subject settings</summary>
        <div className="flex flex-col gap-6 pt-4">
          <section className="flex flex-col gap-3">
            <h3 className="text-h3">Teaching</h3>
            <PreferenceControls subjectId={subject.id} />
          </section>
          {subject.owner_learner_id !== null && (
            <>
              <SubjectSources subject={subject} />
              <PublishPanel subjectId={subject.id} sourceDerived={subject.private_source_derived} />
            </>
          )}
        </div>
      </details>
    </div>
  );
}

/** The one thing to do next, set large under the highlighter (docs/DESIGN.md). The first
 * subject with a step in play is the one offered, or the first subject when none has one; the
 * rest are a click away below. */
function NextUp({ subjects }: { subjects: Subject[] }) {
  const plans = useLessonPlans(subjects.map((s) => s.id));
  const isLoading = plans.some((p) => p.isLoading);
  const at = plans.findIndex((p) => p.data?.steps.some((s) => s.status === "active"));
  const subject = subjects[Math.max(at, 0)];
  const plan = plans[Math.max(at, 0)].data;
  const step = plan?.steps.find((s) => s.status === "active");
  const { data: kc } = useKC(step?.kc_id);
  const practice = useStartPractice(subject.id, kc?.name);

  if (isLoading) return <p className="text-caption text-base-content/70">Loading your plan…</p>;
  if (!plan) {
    return (
      <div className="flex flex-col items-start gap-5">
        <p className="text-caption text-base-content/70">{subject.name}</p>
        <h2 className="text-display max-w-[16ch]">
          Make a plan for <span className="hl">{subject.name}</span>
        </h2>
        <Link to={`/app/lessons?subject=${subject.id}`} className="btn btn-primary btn-lg">
          Plan it
        </Link>
      </div>
    );
  }
  if (!step) {
    return (
      <div className="flex flex-col items-start gap-3">
        <p className="text-caption text-base-content/70">{subject.name}</p>
        <h2 className="text-display max-w-[16ch]">Nothing new is due. Nice work.</h2>
      </div>
    );
  }
  return (
    <div className="flex flex-col items-start gap-6">
      <p className="text-caption text-base-content/70">Next up in {subject.name}</p>
      <h2 className="text-display max-w-[18ch] break-words">
        <span className="hl">
          <MathText>{kc?.name ?? "…"}</MathText>
        </span>
      </h2>
      <div className="flex flex-wrap items-center gap-4">
        <button
          type="button"
          onClick={practice.start}
          disabled={practice.pending || !kc}
          className="btn btn-primary btn-lg"
        >
          <Play size={18} aria-hidden />
          {step.step_type === "review" ? "Start review" : "Start lesson"}
        </button>
        <Link to={`/app/lessons?subject=${subject.id}`} className="text-primary font-semibold">
          See the plan
        </Link>
      </div>
    </div>
  );
}

function ReviewCard({ review, index }: { review: ReviewItem; index: number }) {
  const { data: kc } = useKC(review.kc_id);
  return (
    <li
      className="bg-base-100 border-base-300 shadow-sheet rounded-box border px-4 py-3"
      style={{ rotate: `${[-1.2, 0.8, -0.4][index % 3]}deg` }}
    >
      <p className="text-body truncate font-semibold">
        <MathText>{kc?.name ?? "…"}</MathText>
      </p>
      <p className="text-caption text-base-content/70">
        {review.kind === "retention_check"
          ? "Retention check"
          : review.kind === "transfer_check"
            ? "Transfer check"
            : "Review"}
      </p>
    </li>
  );
}

/** What is due to come back: a small fanned stack of cards rather than a table. */
function ReviewDeck() {
  const { data } = useReviewsDue();
  const due = data ?? [];
  return (
    <section aria-labelledby="reviews" className="flex flex-col gap-4">
      <h2 id="reviews" className="text-h2">
        {due.length === 0
          ? "No reviews due"
          : `${due.length} ${due.length === 1 ? "idea" : "ideas"} to review`}
      </h2>
      {due.length === 0 ? (
        <p className="text-body text-base-content/70">
          Ideas come back here when they are due, so they stick.
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {due.slice(0, 3).map((r, i) => (
            <ReviewCard key={r.kc_id} review={r} index={i} />
          ))}
          {due.length > 3 && (
            <li className="text-caption text-base-content/70 px-1">and {due.length - 3} more</li>
          )}
        </ul>
      )}
    </section>
  );
}

function SubjectTile({ subject }: { subject: Subject }) {
  return (
    <li>
      <Link
        to={`/app/lessons?subject=${subject.id}`}
        className="bg-base-100 border-base-300 hover:border-primary rounded-box flex items-center gap-3 border p-3 transition-colors"
      >
        <SubjectRing subject={subject} size={44} />
        <span className="text-body min-w-0 truncate font-semibold">{subject.name}</span>
      </Link>
    </li>
  );
}

function Today({ subjects }: { subjects: Subject[] }) {
  const date = new Date().toLocaleDateString(undefined, {
    weekday: "long",
    day: "numeric",
    month: "long",
  });
  return (
    <div className="flex flex-col gap-12">
      <h1 className="text-h2 text-base-content/70">
        <span className="sr-only">Today, </span>
        {date}
      </h1>
      <section
        aria-label="Next up"
        className="bg-base-100 border-base-300 rounded-box border p-6 sm:p-10"
      >
        <NextUp subjects={subjects} />
      </section>
      <section aria-labelledby="ways-in" className="flex flex-col gap-4">
        <h2 id="ways-in" className="text-h2">
          Or start your own way
        </h2>
        <WaysIn subjectId={subjects[0].id} />
      </section>
      <div className="grid gap-10 md:grid-cols-2">
        <ReviewDeck />
        <section aria-labelledby="subjects" className="flex flex-col gap-4">
          <h2 id="subjects" className="text-h2">
            Your subjects
          </h2>
          <ul className="flex flex-col gap-2">
            {subjects.map((s) => (
              <SubjectTile key={s.id} subject={s} />
            ))}
            <li>
              <Link
                to="/app/subjects/new"
                className="border-base-content/25 hover:border-primary text-base-content/70 hover:text-base-content rounded-box flex items-center gap-3 border-[1.5px] border-dashed p-3 transition-colors"
              >
                <span className="grid size-11 place-items-center">
                  <Plus size={20} aria-hidden />
                </span>
                <span className="text-body font-semibold">New subject</span>
              </Link>
            </li>
          </ul>
        </section>
      </div>
    </div>
  );
}

/** HOME. Without a subject it is Today; with `?subject=` it is that subject's page. */
export function Lessons() {
  const { data: subjects, isLoading } = useSubjects();
  const [params] = useSearchParams();
  const chosen = subjects?.find((s) => s.id === params.get("subject"));

  if (isLoading) {
    return <p className="text-caption text-base-content/70">Loading subjects…</p>;
  }

  if (!subjects || subjects.length === 0) {
    return (
      <div className="flex max-w-[36rem] flex-col items-start gap-6 py-8">
        <h1 className="text-display">
          What do you want to <span className="hl">learn</span>?
        </h1>
        <p className="text-body text-base-content/70">
          Tell Guru what you are after and it teaches you the first piece straight away, in a few
          short steps. It builds the rest of your plan while you learn.
        </p>
        <Link to="/app/welcome" className="btn btn-primary btn-lg">
          Start your first lesson
        </Link>
      </div>
    );
  }

  return chosen ? <SubjectPage key={chosen.id} subject={chosen} /> : <Today subjects={subjects} />;
}
