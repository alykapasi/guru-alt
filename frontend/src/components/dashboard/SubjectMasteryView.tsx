import { MathText } from "../content/MathText";
import { useState } from "react";
import { Check } from "lucide-react";
import { useSubjectMastery } from "../../api/hooks";
import type { components } from "../../api/schema";
import {
  confidenceWords,
  coverageLabel,
  expectedScorePercent,
  MASTERED_REASON,
  standingOf,
} from "../../lib/mastery";
import { FirstTimeNote } from "../FirstTimeNote";
import { StandingBadge } from "../StandingBadge";
import { Ring } from "../nav/Ring";
import { MasteryEvidence } from "./MasteryEvidence";
import { MasteryRing } from "./MasteryRing";

type TopicMastery = components["schemas"]["TopicMasteryRead"];
type KCMastery = components["schemas"]["KCMasteryRead"];

/** One idea on the map. What is drawn says how Guru knows it: a solid ring is measured, a dashed
 * one with a question mark is only a guess, and an empty dashed one has not been checked.
 * Choosing it shows why, and what it rests on. */
function KCNode({
  kc,
  selected,
  onSelect,
}: {
  kc: KCMastery;
  selected: boolean;
  onSelect: () => void;
}) {
  const standing = standingOf(kc.status ?? "untested", kc.ability);
  const percent = kc.assessed ? Math.round(expectedScorePercent(kc.ability)) : null;
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      className={`rounded-field flex w-40 flex-col items-center gap-2 p-2 text-center transition-colors ${
        selected ? "" : "hover:bg-base-200/70"
      }`}
    >
      <Ring
        share={(percent ?? 0) / 100}
        size={52}
        dashed={!kc.assessed}
        done={standing === "mastered"}
        weak={standing === "weak"}
      >
        {standing === "mastered" ? (
          <Check size={18} className="text-success" />
        ) : standing === "guess" ? (
          "?"
        ) : (
          percent
        )}
      </Ring>
      <span className="text-caption line-clamp-2">
        <span className={selected ? "hl" : undefined}>
          <MathText>{kc.kc_name}</MathText>
        </span>
      </span>
      <StandingBadge standing={standing} />
    </button>
  );
}

/** Why a chosen idea stands where it does, beside the map rather than in a tooltip. */
function KCDetail({ kc }: { kc: KCMastery }) {
  const standing = standingOf(kc.status ?? "untested", kc.ability);
  // A guess has a level too, but only as a guess: which way it leans, never a percentage.
  const lean =
    standing === "guess" && kc.combined_ability != null
      ? kc.combined_ability >= 0
        ? "Guru guesses you may know this."
        : "Guru guesses this may need work."
      : null;
  return (
    <div
      aria-live="polite"
      className="bg-base-200 rounded-field flex flex-col gap-1 px-4 py-3 [&_p]:pl-0"
    >
      <p className="text-body font-semibold">
        <MathText>{kc.kc_name}</MathText>
      </p>
      <p className="text-body">
        {[lean, kc.status_reason ?? (standing === "mastered" ? MASTERED_REASON : null)]
          .filter(Boolean)
          .join(" ")}
      </p>
      {kc.assessed && (
        <p className="text-caption text-base-content/70">
          {Math.round(expectedScorePercent(kc.ability))}% expected score,{" "}
          {confidenceWords(kc.uncertainty)}
        </p>
      )}
      {/* "Mastered" does the most work exactly where the evidence is thinnest, so the evidence
          goes next to it (S14). */}
      <MasteryEvidence kc={kc} />
    </div>
  );
}

/** A topic as a region of the map: its name and standing, then its ideas as rings. */
function TopicRegion({ topic }: { topic: TopicMastery }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const assessed = topic.assessed_kcs > 0;
  const kc = topic.kcs.find((k) => k.kc_id === chosen);
  return (
    <section
      role="group"
      aria-label={topic.topic_name}
      className="bg-base-100 border-base-300 rounded-box flex flex-col gap-4 border p-5"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="text-h2">{topic.topic_name}</h3>
        <p className="text-caption text-base-content/70 flex flex-wrap gap-x-3">
          {assessed ? (
            <>
              <span>{`${Math.round(expectedScorePercent(topic.ability))}% (${confidenceWords(topic.uncertainty)})`}</span>
              <span>{coverageLabel(topic.assessed_kcs, topic.total_kcs)}</span>
            </>
          ) : (
            "not assessed"
          )}
        </p>
      </div>
      <div className="flex flex-wrap gap-1">
        {topic.kcs.map((k) => (
          <KCNode
            key={k.kc_id}
            kc={k}
            selected={k.kc_id === chosen}
            onSelect={() => setChosen(k.kc_id === chosen ? null : k.kc_id)}
          />
        ))}
      </div>
      {kc && <KCDetail kc={kc} />}
    </section>
  );
}

/** Subject → topic → idea, drawn as a map (TECHNICAL_DESIGN §7.4: "Calculus 62% (wide) ...
 * Integrals 40%, integration-by-parts weakest").
 *
 * Percentages are expected score on an average question, and ideas with no evidence behind
 * them say so rather than showing the prior's 50%.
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
          The words beside a number say how sure Guru is of it. It starts out unsure and gets surer
          as you answer. Choose any idea to see why it stands where it does.
        </FirstTimeNote>
      )}
      {data.topics.length === 0 ? (
        <p className="text-caption text-base-content/70">No topics yet in this subject.</p>
      ) : (
        <div className="flex flex-col gap-4">
          {data.topics.map((topic) => (
            <TopicRegion key={topic.topic_id} topic={topic} />
          ))}
        </div>
      )}
    </div>
  );
}
