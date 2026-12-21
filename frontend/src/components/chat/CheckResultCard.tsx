import {
  Check,
  CircleCheck,
  CircleDot,
  CircleHelp,
  TrendingDown,
  TrendingUp,
  X,
} from "lucide-react";
import type { CheckComponent, CheckResult } from "../../api/sse";
import { expectedScorePercent, masteryQualifier } from "../../lib/mastery";

/** What happened to an answer the learner gave in conversation (S15).
 *
 * Their answer was already being graded, moving mastery, rescheduling the card and revising
 * the plan — and the only evidence was the tutor's reply, which is not a record. This is the
 * record: what it scored, which components moved, and why it fell short where the grader
 * could actually say.
 *
 * The rule throughout is that absent evidence is shown as absent. A component the grader
 * could not score separately shows no score rather than the item's aggregate (S10), and a
 * component nothing diagnosed shows no reason rather than a plausible one (S09) — because
 * "we could not tell" and "it was fine" are different things to tell somebody about their
 * own work. */

/** The failure kinds, in the learner's terms rather than the grader's vocabulary. Each says
 * what it means for them, since the label alone ("procedural") is jargon at the exact moment
 * somebody is already struggling. */
const FAILURE_COPY: Record<string, string> = {
  notation: "The idea was right — the notation wasn't",
  procedural: "Right method, slip along the way",
  conceptual: "The idea itself needs another look",
  prerequisite: "Something earlier is getting in the way",
};

/** Prior occurrences before the same mistake stops reading as a slip — matches
 * RECURRENCE_MIN in app/learning/feedback.py, which is what changes the teaching. Showing it
 * at a different point from where the teaching changes would tell the learner one thing while
 * the tutor did another. */
const RECURRENCE_MIN = 2;

/** 3 -> "3rd". Teens are the case the naive version gets wrong; the count is bounded by the
 * server's lookback, not by anything that keeps it under ten. */
function ordinal(n: number): string {
  if (n % 100 >= 11 && n % 100 <= 13) return `${n}th`;
  return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th"}`;
}

/** Said plainly, because the learner is owed the same distinction the teaching makes: one
 * attempt cannot tell a slip from a settled wrong idea, and a run of them can. */
function Recurrence({ times }: { times: number }) {
  if (times < RECURRENCE_MIN) return null;
  return (
    <span className="text-warning text-caption">{ordinal(times + 1)} time this has come up</span>
  );
}

function Movement({ component }: { component: CheckComponent }) {
  const before = expectedScorePercent(component.prior_ability);
  const after = expectedScorePercent(component.ability);
  const delta = after - before;
  // Below a tenth of a point the arrow would be claiming a direction the estimate does not
  // really have, so it is shown as unchanged instead.
  const moved = Math.abs(delta) >= 0.1;
  const Icon = !moved ? CircleDot : delta > 0 ? TrendingUp : TrendingDown;
  const tone = !moved ? "text-base-content/70" : delta > 0 ? "text-success" : "text-warning";

  return (
    <span className={`text-caption inline-flex items-center gap-1 ${tone}`}>
      <Icon size={13} aria-hidden />
      {moved ? (
        <>
          {Math.round(before)}% → {Math.round(after)}%
        </>
      ) : (
        <>unchanged at {Math.round(after)}%</>
      )}
    </span>
  );
}

type Criterion = NonNullable<CheckResult["criteria"]>[number];

const VERDICT = {
  met: { label: "Met", icon: Check, tone: "text-success" },
  not_met: { label: "Not yet", icon: X, tone: "text-warning" },
  unclear: { label: "Couldn't tell", icon: CircleHelp, tone: "text-base-content/70" },
} as const;

/** What the photo showed (W8), one line for each thing that was checked. */
function Criteria({ criteria }: { criteria: Criterion[] }) {
  return (
    <ul aria-label="What the photo showed" className="flex flex-col gap-2">
      {criteria.map((c) => {
        const { label, icon: Icon, tone } = VERDICT[c.verdict];
        return (
          <li key={c.criterion} className="flex items-start gap-2">
            <Icon size={16} className={`mt-1 shrink-0 ${tone}`} aria-hidden />
            <div>
              <p className="text-body">
                {c.criterion} <span className={`text-caption ${tone}`}>{label}</span>
              </p>
              {c.note && <p className="text-caption text-base-content/70">{c.note}</p>}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function headline(result: CheckResult): string {
  if (result.self_reported) return "You said how it went";
  if (result.recorded === false) return "Not marked: the photo didn't show enough";
  return result.correct ? "Marked correct" : "Marked — not quite yet";
}

export function CheckResultCard({ result }: { result: CheckResult }) {
  const criteria = result.criteria ?? [];
  // Neither the learner's word nor a photo that hid something moved anything, so there is no
  // score and no movement to show (W8).
  const marked = !result.self_reported && result.recorded !== false;
  return (
    <section
      aria-label="How your answer was graded"
      className="border-base-300 bg-base-200/40 mx-auto flex w-full max-w-3xl flex-col gap-3 rounded-box border px-4 py-3"
    >
      <div className="flex items-center gap-2">
        <CircleCheck
          size={16}
          className={marked && result.correct ? "text-success" : "text-base-content/70"}
          aria-hidden
        />
        <p className="text-body text-base-content/90">{headline(result)}</p>
        {marked && (
          <span className="text-caption text-base-content/70 ml-auto">
            {criteria.length > 0
              ? `${criteria.filter((c) => c.verdict === "met").length} of ${criteria.length} met`
              : `scored ${Math.round(result.score * 100)}%`}
          </span>
        )}
      </div>

      {criteria.length > 0 && <Criteria criteria={criteria} />}

      {marked && (
        <ul className="flex flex-col gap-2">
          {result.components.map((component) => (
            <li key={component.kc_id} className="flex flex-col gap-1">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <span className="text-caption text-base-content/80">{component.kc_name}</span>
                {component.score !== null && (
                  <span className="text-caption text-base-content/70">
                    {Math.round(component.score * 100)}% on this part
                  </span>
                )}
                <Movement component={component} />
                <span className="text-caption text-base-content/70">
                  {masteryQualifier(component.uncertainty)}
                </span>
              </div>
              {component.failure_kind && (
                <p className="text-caption text-base-content/70 flex flex-wrap items-baseline gap-x-2">
                  <span>
                    {FAILURE_COPY[component.failure_kind] ?? "Worth another look"}
                    {component.failure_detail ? ` — ${component.failure_detail}` : ""}
                  </span>
                  {component.recurrence !== null && <Recurrence times={component.recurrence} />}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}

      <p className="text-caption text-base-content/70">
        {result.self_reported
          ? "Kept, and used to decide when this comes back. It doesn't count as shown."
          : marked
            ? "Percentages are your expected score on a question of average difficulty, not how much of the topic you know."
            : "Nothing was counted either way. Add a photo of the same attempt that shows the rest."}
      </p>
    </section>
  );
}
