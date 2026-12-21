import { MathText } from "../content/MathText";
import { Loader } from "lucide-react";
import { useBranchAction, useSubjectMap } from "../../api/hooks";
import type { components } from "../../api/schema";
import { GroundingNote } from "./GroundingNote";
import { StandingBadge } from "../StandingBadge";
import { useStandings } from "../../hooks/useStandings";

type Topic = components["schemas"]["MapTopicRead"];

const SEARCH_COPY: Record<NonNullable<Topic["sourcing"]>, string | null> = {
  pending: "Looking for sources…",
  done: null,
  failed: "The search for sources didn't work.",
  off: "Searching for sources isn't set up here.",
};

/** The whole subject, branch by branch (W6): what is mapped, what is not mapped yet, and what
 * each component rests on. Mapping a branch adds that branch and nothing else. */
export function SubjectMapPanel({
  subjectId,
  sourcesOnly,
}: {
  subjectId: string;
  /** Taught only from the learner's files, so there is nothing to search for. */
  sourcesOnly: boolean;
}) {
  const { data: map } = useSubjectMap(subjectId);
  const standings = useStandings(subjectId);
  const act = useBranchAction(subjectId);
  if (!map?.topics.length) return null;
  const unsourced = map.topics.some((t) => t.kcs.some((k) => k.grounding.state === "model_only"));

  return (
    <section
      aria-labelledby="subject-map"
      className="bg-base-100 border-base-300 rounded-box flex flex-col gap-4 border p-5 sm:p-6"
    >
      <h2 id="subject-map" className="text-h2">
        Map
      </h2>
      {map.left_out && <p className="text-body">Left out: {map.left_out}</p>}
      {map.grounding_tracked && unsourced && (
        <p className="text-caption text-base-content/70">
          Until Guru has a source for something, answers on it count for half and it can't be marked
          mastered.
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {map.topics.map((topic) => {
          const busy = act.isPending && act.variables.topicId === topic.id;
          const search = topic.sourcing && SEARCH_COPY[topic.sourcing];
          return (
            <li key={topic.id} className="border-base-300 rounded-field border px-3 py-2">
              {topic.mapped ? (
                <details>
                  <summary className="text-body cursor-pointer font-semibold">
                    {topic.name}
                    <span className="text-caption text-base-content/70 ml-2 font-normal">
                      {topic.kcs.filter((k) => k.grounding.state !== "model_only").length} of{" "}
                      {topic.kcs.length} with a source
                    </span>
                  </summary>
                  <ul className="flex flex-col gap-3 py-3">
                    {topic.kcs.map((kc) => (
                      <li key={kc.id} className="flex flex-col gap-1">
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                          <p className="text-body">
                            <MathText>{kc.name}</MathText>
                          </p>
                          <StandingBadge standing={standings.get(kc.id) ?? "untested"} />
                        </div>
                        <GroundingNote grounding={kc.grounding} />
                      </li>
                    ))}
                  </ul>
                </details>
              ) : (
                <>
                  <p className="text-body font-semibold">
                    {topic.name}
                    <span className="text-caption text-base-content/70 ml-2 font-normal">
                      Not mapped yet
                    </span>
                  </p>
                  {topic.description && (
                    <p className="text-caption text-base-content/70">{topic.description}</p>
                  )}
                </>
              )}
              <div className="flex flex-wrap items-center gap-x-3" aria-live="polite">
                {search && <p className="text-caption text-base-content/70">{search}</p>}
                {map.editable && !topic.mapped && (
                  <button
                    type="button"
                    className="btn btn-outline btn-sm mt-2"
                    aria-label={`Map ${topic.name}`}
                    disabled={act.isPending}
                    onClick={() => act.mutate({ topicId: topic.id, action: "expand" })}
                  >
                    {busy && <Loader size={14} className="animate-spin" aria-hidden />}
                    {busy ? "Mapping…" : "Map this branch"}
                  </button>
                )}
                {map.editable &&
                  topic.mapped &&
                  !sourcesOnly &&
                  topic.sourcing !== "pending" &&
                  topic.sourcing !== "off" && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-xs"
                      aria-label={`Search for sources for ${topic.name}`}
                      disabled={act.isPending}
                      onClick={() => act.mutate({ topicId: topic.id, action: "sources" })}
                    >
                      {topic.sourcing ? "Search again" : "Find sources"}
                    </button>
                  )}
              </div>
              {act.isError && act.variables.topicId === topic.id && (
                <p role="alert" className="text-caption text-error">
                  That didn't work. Try again.
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
