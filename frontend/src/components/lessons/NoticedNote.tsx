import { useState } from "react";
import { Link } from "react-router-dom";
import { Check } from "lucide-react";
import { usePreferences, useSetPreference } from "../../api/hooks";
import { optionLabel } from "../preferences/preferenceCopy";
import {
  GUESSED,
  NOTICED_ORDER,
  NOTICED_SENTENCE,
  type FirstLessonState,
  type Noticed,
  type NoticedKey,
} from "./firstLesson";

function sentence(k: NoticedKey, value: string): string {
  return (NOTICED_SENTENCE[k] as Record<string, string>)[value] ?? "";
}

/** The first lesson's margin note (docs/DESIGN.md "Lesson focus mode"): what Guru has noticed
 * about how the learner learns, said plainly as it happens. Once the first answer is marked it
 * says what Guru will start from, and offers the rest as settings, each one editable and none
 * saved until the learner keeps them. It is a side note throughout: the lesson's own next step
 * is the page's main button, never one of these. */
export function NoticedNote({
  noticed,
  closed,
  review,
  planHref,
  onClose,
}: {
  noticed: Noticed;
  closed: FirstLessonState["closed"];
  /** True once the lesson's question has been marked: the note becomes the settings. */
  review: boolean;
  planHref: string;
  onClose: (how: NonNullable<FirstLessonState["closed"]>) => void;
}) {
  const keys = NOTICED_ORDER.filter((k) => noticed[k] !== undefined);
  const settable = keys.filter((k) => k !== GUESSED);
  const guessed = noticed[GUESSED];
  const { data: prefs } = usePreferences();
  const setPreference = useSetPreference();
  const [choice, setChoice] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState(false);
  const valueOf = (k: NoticedKey) => choice[k] ?? (noticed[k] as string);

  async function save() {
    setFailed(false);
    try {
      for (const k of settable) await setPreference.mutateAsync({ key: k, value: valueOf(k) });
      onClose("saved");
    } catch {
      setFailed(true);
    }
  }

  const frame =
    "bg-base-100 border-base-300 border-l-accent rounded-box flex flex-col gap-4 border border-l-4 p-5";

  if (!review) {
    return (
      <section aria-label="What I'm noticing" className={frame}>
        <p className="text-eyebrow">What I'm noticing</p>
        {keys.length === 0 ? (
          <p className="text-body text-base-content/70">
            As we go, I'll note how you seem to like to learn, and start from there.
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {keys.map((k) => (
              <li key={k} className="text-body animate-enter flex gap-2">
                <Check size={18} aria-hidden className="text-primary mt-1 shrink-0" />
                {sentence(k, noticed[k] as string)}
              </li>
            ))}
          </ul>
        )}
      </section>
    );
  }

  const plan = (
    <Link to={planHref} className="text-primary w-fit font-semibold">
      See your plan
    </Link>
  );
  // One choice is thin evidence, and it says so.
  const guess = guessed && (
    <p className="text-body">
      {sentence(GUESSED, guessed)}{" "}
      <span className="text-base-content/70">
        Guru starts from that. What you do from here counts for more.
      </span>
    </p>
  );

  if (closed || settable.length === 0) {
    return (
      <section aria-label="Here's what I noticed" className={frame}>
        {guess}
        {(closed || !guess) && (
          <p className="text-body text-base-content/70">
            {closed === "saved"
              ? "Saved. You can change these any time on your Account page."
              : closed === "dismissed"
                ? "No settings saved. Guru will keep adapting as you go."
                : "Not much yet, and that's fine. Guru will keep adapting as you go."}
          </p>
        )}
        {plan}
      </section>
    );
  }

  return (
    <section aria-label="Here's what I noticed" className={frame}>
      <h2 className="text-h3">Here's what I noticed</h2>
      {guess}
      <p className="text-body text-base-content/70">
        You can fix {settable.length === 1 ? "this" : "these"} as{" "}
        {settable.length === 1 ? "a setting" : "settings"}, or let Guru keep adapting.
      </p>
      <ul className="flex flex-col gap-4">
        {settable.map((k) => {
          const pref = prefs?.find((p) => p.key === k);
          const label = pref?.label ?? k;
          return (
            <li key={k} className="flex flex-col gap-1.5">
              <p className="text-body">{sentence(k, noticed[k] as string)}</p>
              <label className="text-caption text-base-content/70 flex items-center justify-between gap-3">
                <span>{label}</span>
                <select
                  aria-label={label}
                  className="select select-sm"
                  value={valueOf(k)}
                  onChange={(e) => setChoice((c) => ({ ...c, [k]: e.target.value }))}
                >
                  {(pref?.options ?? [valueOf(k)]).map((option) => (
                    <option key={option} value={option}>
                      {optionLabel(option)}
                    </option>
                  ))}
                </select>
              </label>
            </li>
          );
        })}
      </ul>
      {failed && (
        <p role="alert" className="text-caption text-error">
          Those didn't save. Try again.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          className="btn btn-outline btn-sm"
          disabled={setPreference.isPending}
          onClick={() => void save()}
        >
          {settable.length === 1 ? "Keep this setting" : "Keep these settings"}
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => onClose("dismissed")}>
          Not now
        </button>
      </div>
    </section>
  );
}
