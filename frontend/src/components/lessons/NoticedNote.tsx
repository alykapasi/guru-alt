import { useState } from "react";
import { Link } from "react-router-dom";
import { Check } from "lucide-react";
import { usePreferences, useSetPreference } from "../../api/hooks";
import { optionLabel } from "../preferences/preferenceCopy";
import {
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
 * turns into the settings those notes suggest, each one editable, and nothing is saved until
 * the learner keeps them. */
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
  const { data: prefs } = usePreferences();
  const setPreference = useSetPreference();
  const [choice, setChoice] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState(false);
  const valueOf = (k: NoticedKey) => choice[k] ?? (noticed[k] as string);

  async function save() {
    setFailed(false);
    try {
      for (const k of keys) await setPreference.mutateAsync({ key: k, value: valueOf(k) });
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
            As we go, I'll note how you seem to like to learn. Nothing is saved unless you say so.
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

  const next = (
    <Link to={planHref} className="btn btn-primary w-fit">
      See your plan
    </Link>
  );

  if (closed) {
    return (
      <section aria-label="Your settings" className={frame}>
        <p className="text-body">
          {closed === "saved"
            ? "Saved. You can change these any time on your Account page."
            : "Nothing saved. Guru will keep adapting as you go."}
        </p>
        {next}
      </section>
    );
  }

  return (
    <section aria-label="Here's what I noticed" className={frame}>
      <h2 className="text-h3">Here's what I noticed</h2>
      {keys.length === 0 ? (
        <>
          <p className="text-body text-base-content/70">
            Not much yet, and that's fine. Guru will keep adapting as you go.
          </p>
          {next}
        </>
      ) : (
        <>
          <p className="text-body text-base-content/70">
            Keep these as your settings, or change any of them first.
          </p>
          <ul className="flex flex-col gap-4">
            {keys.map((k) => {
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
          <div className="flex flex-wrap gap-3">
            <button
              type="button"
              className="btn btn-primary"
              disabled={setPreference.isPending}
              onClick={() => void save()}
            >
              Keep these settings
            </button>
            <button type="button" className="btn btn-ghost" onClick={() => onClose("dismissed")}>
              Not now
            </button>
          </div>
        </>
      )}
    </section>
  );
}
