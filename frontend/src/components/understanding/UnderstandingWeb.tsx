import { useMemo, useState } from "react";
import { useSubjectWeb } from "../../api/hooks";
import { useMediaQuery, WIDE_QUERY } from "../../hooks/useMediaQuery";
import { standingOf } from "../../lib/mastery";
import { MathText } from "../content/MathText";
import { SidePanel } from "../layout/SidePanel";
import { StandingBadge } from "../StandingBadge";
import { ListView } from "./ListView";
import { prerequisitesOf, type WebNode } from "./web";
import { WebView } from "./WebView";
import { WhyPanel } from "./WhyPanel";

/** How ready the learner is for a goal: everything it rests on, foundations first (W10). */
function Readiness({
  goal,
  needs,
  onSelect,
}: {
  goal: WebNode;
  needs: WebNode[];
  onSelect: (id: string) => void;
}) {
  const ready = needs.filter((n) => standingOf(n) === "solid").length;
  return (
    <section
      aria-label="What this goal needs"
      className="bg-base-100 border-base-300 rounded-box flex flex-col gap-2 border px-4 py-3"
    >
      <p className="text-body">
        {needs.length === 0 ? (
          <>
            <MathText>{goal.kc_name}</MathText> doesn't build on anything else here.
          </>
        ) : (
          <>
            You've mastered {ready} of the {needs.length} {needs.length === 1 ? "idea" : "ideas"}{" "}
            that <MathText>{goal.kc_name}</MathText> builds on.
          </>
        )}
      </p>
      <ol className="flex flex-col">
        {needs.map((n) => (
          <li key={n.kc_id}>
            <button
              type="button"
              onClick={() => onSelect(n.kc_id)}
              className="rounded-field hover:bg-base-200 flex w-full flex-wrap items-center gap-x-3 gap-y-1 px-2 py-1.5 text-left"
            >
              <span className="text-body">
                <MathText>{n.kc_name}</MathText>
              </span>
              {n.other_subject && (
                <span className="text-caption text-base-content/80">from {n.other_subject}</span>
              )}
              <span className="ml-auto">
                <StandingBadge standing={standingOf(n)} />
              </span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** The understanding web (W10): every idea in a subject, what it builds on, where the learner
 * stands on it and how sure Guru is. Choosing an idea says why; choosing a goal shows what it
 * needs. Narrow screens get the list, which says everything the drawing does. */
export function UnderstandingWeb({ subjectId }: { subjectId: string }) {
  const { data, isError } = useSubjectWeb(subjectId);
  const wide = useMediaQuery(WIDE_QUERY);
  const [asList, setAsList] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [goal, setGoal] = useState("");

  const nodes = useMemo(() => data?.nodes ?? [], [data]);
  const edges = useMemo(() => data?.edges ?? [], [data]);
  const needs = useMemo(
    () => (goal ? prerequisitesOf(goal, nodes, edges) : []),
    [goal, nodes, edges],
  );
  const marked = useMemo(
    () => (goal ? new Set([goal, ...needs.map((n) => n.kc_id)]) : null),
    [goal, needs],
  );

  if (isError) {
    return (
      <p role="alert" className="text-caption text-error">
        Couldn't load your map. Reload the page to try again.
      </p>
    );
  }
  if (!data) return <p className="text-caption text-base-content/70">Loading your map…</p>;
  if (nodes.length === 0) {
    return <p className="text-caption text-base-content/70">No topics yet in this subject.</p>;
  }

  const node = nodes.find((n) => n.kc_id === selected);
  const goalNode = nodes.find((n) => n.kc_id === goal);
  const toggle = (id: string) => setSelected(id === selected ? null : id);
  const View = wide && !asList ? WebView : ListView;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <label className="text-body flex flex-wrap items-center gap-2">
          What do you want to be ready for?
          <select
            className="select select-sm w-auto max-w-64"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          >
            <option value="">No goal chosen</option>
            {nodes
              .filter((n) => !n.other_subject)
              .map((n) => (
                <option key={n.kc_id} value={n.kc_id}>
                  {n.kc_name}
                </option>
              ))}
          </select>
        </label>
        {wide && (
          <button
            type="button"
            className="btn btn-ghost btn-sm ml-auto"
            onClick={() => setAsList(!asList)}
          >
            {asList ? "Show as a web" : "Show as a list"}
          </button>
        )}
      </div>
      {goalNode && <Readiness goal={goalNode} needs={needs} onSelect={setSelected} />}
      <div className="flex items-start gap-4">
        <div className="min-w-0 flex-1">
          <View nodes={nodes} edges={edges} selected={selected} marked={marked} onSelect={toggle} />
        </div>
        <SidePanel
          open={node !== undefined}
          onClose={() => setSelected(null)}
          side="right"
          label="Why it stands there"
          width="w-80 rounded-box border sticky top-4 max-h-[calc(100svh-2rem)]"
        >
          {node && (
            <WhyPanel
              key={node.kc_id}
              node={node}
              nodes={nodes}
              subjectId={subjectId}
              isGoal={goal === node.kc_id}
              onSelect={setSelected}
              onGoal={() => setGoal(node.kc_id)}
            />
          )}
        </SidePanel>
      </div>
    </div>
  );
}
