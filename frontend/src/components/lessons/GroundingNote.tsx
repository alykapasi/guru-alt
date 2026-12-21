import type { components } from "../../api/schema";

type Grounding = components["schemas"]["GroundingRead"];

const STATES: Record<Grounding["state"], string> = {
  sourced: "Sourced",
  partly_sourced: "Partly sourced",
  model_only: "No source yet",
};

const TIERS: Record<Grounding["sources"][number]["tier"], string> = {
  reference: "reference work",
  trusted: "trusted site",
  wide: "wider web",
};

/** What stands behind a component (W6): its state, the pages found for it with how reliable each
 * site is, and what good sources disagree about. */
export function GroundingNote({ grounding }: { grounding: Grounding }) {
  const { state, sources, uploads, contested } = grounding;
  return (
    <div className="text-caption text-base-content/70 flex flex-col gap-1">
      {contested && (
        <p>
          <span className="text-base-content font-semibold">Contested.</span> {contested}
        </p>
      )}
      {sources.length === 0 ? (
        <p>
          {STATES[state]}
          {uploads > 0
            ? ": your own material."
            : ". Guru is teaching this from general knowledge, so check anything important."}
        </p>
      ) : (
        <details>
          <summary className="cursor-pointer">
            {STATES[state]}: {sources.length} {sources.length === 1 ? "page" : "pages"}
            {uploads > 0 && " and your own material"}
          </summary>
          <ul className="flex flex-col gap-1 pt-1">
            {sources.map((s) => (
              <li key={s.url} className="break-words">
                <a href={s.url} target="_blank" rel="noreferrer" className="link">
                  {s.title || s.site}
                </a>{" "}
                ({s.site}, {TIERS[s.tier]})
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
