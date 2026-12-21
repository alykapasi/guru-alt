import { useSubjectMastery } from "../../api/hooks";
import { coverageLabel } from "../../lib/mastery";
import { FirstTimeNote } from "../FirstTimeNote";
import { UnderstandingWeb } from "../understanding/UnderstandingWeb";
import { MasteryRing } from "./MasteryRing";

/** One subject's progress: the expected score overall, then the understanding web (W10).
 *
 * Percentages are expected score on an average question, and a subject with no evidence behind it
 * says so rather than showing the prior's 50%.
 */
export function SubjectMasteryView({ subjectId }: { subjectId: string }) {
  const { data } = useSubjectMastery(subjectId);
  if (!data) {
    return <p className="text-caption text-base-content/70">Loading mastery…</p>;
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center gap-6">
        <MasteryRing
          ability={data.ability}
          uncertainty={data.uncertainty}
          assessed={data.assessed_kcs > 0}
        />
        <div>
          <p className="text-h3">Expected score</p>
          <p className="text-caption text-base-content/70">
            On a question of average difficulty, not the share of the subject covered.
          </p>
          <p className="text-caption text-base-content/70">
            {data.topics.length} topic{data.topics.length === 1 ? "" : "s"}
            {/* The ring already says "not assessed"; the count adds something once some is. */}
            {data.assessed_kcs > 0 && `, ${coverageLabel(data.assessed_kcs, data.total_kcs)}`}
          </p>
        </div>
      </div>
      {data.assessed_kcs > 0 && (
        <FirstTimeNote what="confidence" where={subjectId}>
          Each bar shows where your score probably lies. It starts out wide, because Guru is unsure,
          and narrows as you answer. Choose any idea to see why it stands where it does.
        </FirstTimeNote>
      )}
      <UnderstandingWeb subjectId={subjectId} />
    </div>
  );
}
