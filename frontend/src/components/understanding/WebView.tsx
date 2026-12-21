import { useEffect, useMemo, useRef } from "react";
import { standingOf, type Standing } from "../../lib/mastery";
import { MathText } from "../content/MathText";
import { StandingBadge } from "../StandingBadge";
import { Band } from "./Band";
import { layout, NODE, type WebEdge, type WebNode } from "./web";

/** The outline says how Guru knows: solid is measured, dotted is a guess, dashed is unchecked. */
const OUTLINE: Record<Standing, string> = {
  untested: "border-dashed border-base-content/40",
  "guess-weak": "border-dotted border-warning",
  "guess-shaky": "border-dotted border-primary",
  weak: "border-warning",
  shaky: "border-primary",
  solid: "border-success",
};

/** A subject drawn as its ideas and what each one builds on, foundations on the left. */
export function WebView({
  nodes,
  edges,
  selected,
  marked,
  onSelect,
}: {
  nodes: WebNode[];
  edges: WebEdge[];
  selected: string | null;
  /** The goal and everything it rests on, or null when no goal is chosen. */
  marked: Set<string> | null;
  onSelect: (id: string) => void;
}) {
  const { placed, width, height } = useMemo(() => layout(nodes, edges), [nodes, edges]);
  // A wide web runs off to the right, so an idea chosen from a list or the panel is brought into
  // view. Sideways only: moving the page itself would lose the learner's place.
  const box = useRef<HTMLDivElement>(null);
  const at = selected ? placed.get(selected)?.x : undefined;
  useEffect(() => {
    const el = box.current;
    if (!el || at === undefined) return;
    const hidden = at < el.scrollLeft || at + NODE.width > el.scrollLeft + el.clientWidth;
    if (hidden) el.scrollLeft = at - (el.clientWidth - NODE.width) / 2;
  }, [at]);
  const lit = (e: WebEdge) =>
    marked
      ? marked.has(e.kc_id) && marked.has(e.prereq_kc_id)
      : e.kc_id === selected || e.prereq_kc_id === selected;

  return (
    <div ref={box} className="border-base-300 bg-base-100 rounded-box overflow-auto border p-5">
      <div className="relative" style={{ width, height }}>
        <svg aria-hidden width={width} height={height} className="absolute inset-0">
          {edges.map((e) => {
            const from = placed.get(e.prereq_kc_id);
            const to = placed.get(e.kc_id);
            if (!from || !to) return null;
            const [x1, y1] = [from.x + NODE.width, from.y + NODE.height / 2];
            const [x2, y2] = [to.x, to.y + NODE.height / 2];
            const bend = Math.max((x2 - x1) / 2, NODE.gapX / 2);
            return (
              <path
                key={`${e.prereq_kc_id}-${e.kc_id}`}
                d={`M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}`}
                fill="none"
                strokeWidth={lit(e) ? 2.5 : 1.5}
                className={lit(e) ? "stroke-primary" : "stroke-base-content/25"}
              />
            );
          })}
        </svg>
        <ul>
          {[...placed.values()].map(({ node, x, y }) => {
            const standing = standingOf(node);
            const on = node.kc_id === selected || marked?.has(node.kc_id);
            return (
              <li key={node.kc_id} className="absolute" style={{ left: x, top: y }}>
                <button
                  type="button"
                  aria-pressed={node.kc_id === selected}
                  onClick={() => onSelect(node.kc_id)}
                  style={{ width: NODE.width, height: NODE.height }}
                  className={`rounded-field hover:bg-base-200 flex flex-col items-start gap-1.5 overflow-hidden border-2 p-2.5 text-left transition-colors ${OUTLINE[standing]} ${
                    on ? "bg-primary/10 outline-primary outline-2 outline-offset-2" : "bg-base-100"
                  }`}
                >
                  <span className="text-caption line-clamp-2 shrink-0 font-semibold">
                    <MathText>{node.kc_name}</MathText>
                  </span>
                  <StandingBadge standing={standing} />
                  {node.other_subject ? (
                    <span className="text-caption text-base-content/70 truncate">
                      From {node.other_subject}
                    </span>
                  ) : (
                    <Band of={node} />
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
