import { useMemo } from "react";
import { useSubjectMastery } from "../api/hooks";
import { standingOf, type Standing } from "../lib/mastery";

/** Where each idea in a subject stands, by component id: the same reading everywhere (W9). */
export function useStandings(subjectId: string): Map<string, Standing> {
  const { data } = useSubjectMastery(subjectId);
  return useMemo(
    () =>
      new Map(
        (data?.topics ?? []).flatMap((t) =>
          (t.kcs ?? []).map(
            (k) => [k.kc_id, standingOf(k.status ?? "untested", k.ability)] as const,
          ),
        ),
      ),
    [data],
  );
}
