import { useCallback, useEffect, useState } from "react";
import type { LessonView } from "./lessonView";

/** The first lesson (Stage C): onboarding as a short lesson rather than a survey. Small
 * choices the learner makes while learning say how they like to learn. Wanting to try first, or to
 * see an example, is one click's worth of evidence, so it becomes a starting guess in the profile
 * (W4, W9) that later behaviour can overturn. How an explanation was pitched and how much help
 * was wanted have no belief behind them, so those are offered back as settings, saved only if
 * the learner says so. Nothing here asks "how do you learn best?". */

/** What a choice suggests, keyed and valued exactly as the preference catalog has them
 * (`app/learning/preferences.py`), so a saved note is an ordinary setting. */
export interface Noticed {
  guidance?: "guided" | "exploration";
  explanation_level?: "introductory" | "standard" | "advanced";
  hints?: "fewer" | "more";
}

export type NoticedKey = keyof Noticed;

/** What is kept as a guess rather than offered as a setting. */
export const GUESSED: NoticedKey = "guidance";

/** The order the note lists them in: the order a lesson makes them. */
export const NOTICED_ORDER: NoticedKey[] = ["explanation_level", "guidance", "hints"];

/** What Guru saw, in the learner's terms. The setting it suggests sits beside it. */
export const NOTICED_SENTENCE: { [K in NoticedKey]-?: Record<NonNullable<Noticed[K]>, string> } = {
  explanation_level: {
    advanced: "The opening idea felt too easy.",
    standard: "The opening idea was pitched about right.",
    introductory: "The opening idea was a lot at once.",
  },
  guidance: {
    guided: "You wanted to see an example before trying.",
    exploration: "You chose to try it yourself first.",
  },
  hints: {
    more: "You opened the step I held back.",
    fewer: "You answered without opening the step I held back.",
  },
};

/** The three answers to "how was that pitched?", and the level each one suggests. */
export const PITCH_CHOICES: { label: string; level: NonNullable<Noticed["explanation_level"]> }[] =
  [
    { label: "Too easy", level: "advanced" },
    { label: "About right", level: "standard" },
    { label: "Too much", level: "introductory" },
  ];

export interface FirstLessonState {
  noticed: Noticed;
  /** "saved" once the learner kept the settings, "dismissed" once they said not now. */
  closed?: "saved" | "dismissed";
}

const key = (conversationId: string) => `guru:first-lesson:${conversationId}`;

function load(conversationId: string): FirstLessonState {
  try {
    const raw = sessionStorage.getItem(key(conversationId));
    if (raw) return JSON.parse(raw) as FirstLessonState;
  } catch {
    // Storage refused or a stale shape: start the note again rather than fail the lesson.
  }
  return { noticed: {} };
}

/** The note for one first lesson, kept for the tab's life so a reload mid-lesson keeps it. It
 * lives only in the browser until the learner saves it as settings. */
export function useFirstLesson(conversationId: string | undefined) {
  const [state, setState] = useState<FirstLessonState>(() =>
    conversationId ? load(conversationId) : { noticed: {} },
  );

  useEffect(() => {
    if (!conversationId) return;
    try {
      sessionStorage.setItem(key(conversationId), JSON.stringify(state));
    } catch {
      // Private mode or a full store: the note still works, it just will not survive a reload.
    }
  }, [conversationId, state]);

  const notice = useCallback(<K extends NoticedKey>(k: K, value: Noticed[K]) => {
    setState((s) => ({ ...s, noticed: { ...s.noticed, [k]: value } }));
  }, []);
  /** Notice only if nothing has been noticed for this yet: a first signal is not overwritten by
   * a weaker later one. */
  const noticeOnce = useCallback(<K extends NoticedKey>(k: K, value: Noticed[K]) => {
    setState((s) =>
      s.noticed[k] !== undefined ? s : { ...s, noticed: { ...s.noticed, [k]: value } },
    );
  }, []);
  const close = useCallback((closed: FirstLessonState["closed"]) => {
    setState((s) => ({ ...s, closed }));
  }, []);

  return { ...state, notice, noticeOnce, close };
}

/** The first lesson as a session page runs it: the note, plus what the lesson's own choices say.
 * `conversationId` is undefined for any other session, which notices nothing.
 *
 * - Trying first skips the worked example until the question is answered; it is there to read
 *   afterwards, when it can be checked against what the learner did.
 * - Opening the held-back step before answering is asking for a hint; afterwards it is only
 *   checking the answer.
 * - Answering with the worked example on screen and its last step still closed is working it
 *   out without the hint. A step opened first was noticed when it was opened. */
export function useFirstLessonSession(
  conversationId: string | undefined,
  { gated, answered }: { gated: boolean; answered: boolean },
) {
  const lesson = useFirstLesson(conversationId);
  const first = conversationId !== undefined;
  const { noticed, noticeOnce } = lesson;
  const lessonView: LessonView = {
    skip: first && gated && noticed.guidance === "exploration" ? ["example"] : [],
    onRevealStep: first && gated ? () => noticeOnce("hints", "more") : undefined,
  };
  const sawExample = first && noticed.guidance === "guided";
  useEffect(() => {
    if (sawExample && answered) noticeOnce("hints", "fewer");
  }, [sawExample, answered, noticeOnce]);
  return { ...lesson, lessonView };
}
