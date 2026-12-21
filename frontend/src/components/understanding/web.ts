import type { components } from "../../api/schema";

export type WebNode = components["schemas"]["WebNodeRead"];
export type WebEdge = components["schemas"]["WebEdgeRead"];

export const NODE = { width: 208, height: 124, gapX: 72, gapY: 16 };

export interface Placed {
  node: WebNode;
  x: number;
  y: number;
}

/** How many unlinked ideas sit side by side, unless the linked ones already spread wider. */
const LOOSE_PER_ROW = 4;

/** Where each idea is drawn: one column for each layer of prerequisites, foundations first. In a
 * column, each idea sits near the ones it builds on, so fewer lines cross; a short column is
 * centred on the tallest. Ideas linked to nothing
 * go in rows underneath, or a subject without links would be one long column. */
export function layout(
  nodes: WebNode[],
  edges: WebEdge[],
): { placed: Map<string, Placed>; width: number; height: number } {
  const before = new Map<string, string[]>();
  for (const e of edges) before.set(e.kc_id, [...(before.get(e.kc_id) ?? []), e.prereq_kc_id]);
  const linked = new Set(edges.flatMap((e) => [e.kc_id, e.prereq_kc_id]));
  const columns: WebNode[][] = [];
  for (const node of nodes) if (linked.has(node.kc_id)) (columns[node.level] ??= []).push(node);

  const row = new Map<string, number>();
  const placed = new Map<string, Placed>();
  const place = (node: WebNode, column: number, r: number) =>
    placed.set(node.kc_id, {
      node,
      x: column * (NODE.width + NODE.gapX),
      y: r * (NODE.height + NODE.gapY),
    });
  const tallest = Math.max(0, ...columns.map((c) => c.length));
  columns.forEach((column, level) => {
    const top = (tallest - column.length) / 2;
    const pull = (n: WebNode) => {
      const rows = (before.get(n.kc_id) ?? []).flatMap((id) => row.get(id) ?? []);
      return rows.length ? rows.reduce((a, b) => a + b, 0) / rows.length : 0;
    };
    [...column]
      .sort((a, b) => pull(a) - pull(b))
      .forEach((node, i) => {
        row.set(node.kc_id, top + i);
        place(node, level, top + i);
      });
  });

  const loose = nodes.filter((n) => !linked.has(n.kc_id));
  const perRow = Math.max(LOOSE_PER_ROW, columns.length);
  loose.forEach((node, i) => place(node, i % perRow, tallest + Math.floor(i / perRow)));

  const across = Math.max(columns.length, Math.min(loose.length, perRow));
  const down = tallest + Math.ceil(loose.length / perRow);
  return {
    placed,
    width: across * (NODE.width + NODE.gapX) - NODE.gapX,
    height: down * (NODE.height + NODE.gapY) - NODE.gapY,
  };
}

/** Everything an idea rests on, however far back, foundations first. */
export function prerequisitesOf(goal: string, nodes: WebNode[], edges: WebEdge[]): WebNode[] {
  const found = new Set<string>();
  const next = [goal];
  while (next.length) {
    const id = next.pop()!;
    for (const e of edges) {
      if (e.kc_id === id && !found.has(e.prereq_kc_id)) {
        found.add(e.prereq_kc_id);
        next.push(e.prereq_kc_id);
      }
    }
  }
  return nodes.filter((n) => found.has(n.kc_id)).sort((a, b) => a.level - b.level);
}
