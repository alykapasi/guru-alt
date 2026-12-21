import { coverageLabel, standingOf } from "../../lib/mastery";
import { MathText } from "../content/MathText";
import { StandingBadge } from "../StandingBadge";
import { Band } from "./Band";
import type { WebNode } from "./web";

/** The same ideas as the web, by topic: what a phone shows, and the web's plain form anywhere. */
export function ListView({
  nodes,
  selected,
  marked,
  onSelect,
}: {
  nodes: WebNode[];
  selected: string | null;
  marked: Set<string> | null;
  onSelect: (id: string) => void;
}) {
  const topics = new Map<string, WebNode[]>();
  for (const n of nodes) {
    const key = n.other_subject ? `From ${n.other_subject}` : n.topic_name;
    topics.set(key, [...(topics.get(key) ?? []), n]);
  }
  return (
    <div className="flex flex-col gap-4">
      {[...topics].map(([name, ideas]) => {
        const assessed = ideas.filter((n) => n.assessed).length;
        return (
          <section
            key={name}
            role="group"
            aria-label={name}
            className="bg-base-100 border-base-300 rounded-box flex flex-col gap-2 border p-4"
          >
            <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
              <h3 className="text-h3">{name}</h3>
              <p className="text-caption text-base-content/70">
                {coverageLabel(assessed, ideas.length)}
              </p>
            </div>
            <ul className="flex flex-col">
              {ideas.map((n) => (
                <li key={n.kc_id}>
                  <button
                    type="button"
                    aria-pressed={n.kc_id === selected}
                    onClick={() => onSelect(n.kc_id)}
                    className={`rounded-field hover:bg-base-200/70 flex w-full flex-wrap items-center gap-x-3 gap-y-1 px-2 py-2.5 text-left ${
                      n.kc_id === selected || marked?.has(n.kc_id) ? "bg-primary/10" : ""
                    }`}
                  >
                    <span className="text-body w-full sm:w-auto sm:flex-1">
                      <MathText>{n.kc_name}</MathText>
                    </span>
                    <StandingBadge standing={standingOf(n)} />
                    <span className="w-24">
                      <Band of={n} />
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
