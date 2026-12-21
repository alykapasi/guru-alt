import { PITCH_CHOICES, type Noticed } from "./firstLesson";

/** The fork a first lesson offers after its idea: see it worked, or have a go. With it, an
 * optional "how was that pitched?" — a lesson that asks nothing about itself would have to
 * guess. */
export function FirstLessonFork({
  pitch,
  total,
  onPitch,
  onTryFirst,
  onExample,
}: {
  pitch: Noticed["explanation_level"];
  /** How many blocks the lesson has. */
  total: number;
  onPitch: (level: NonNullable<Noticed["explanation_level"]>) => void;
  onTryFirst: () => void;
  onExample: () => void;
}) {
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 pb-3 sm:px-6">
      <div
        role="group"
        aria-label="How was that pitched?"
        className="flex flex-wrap items-center gap-2"
      >
        <span className="text-caption text-base-content/70 mr-1">How was that pitched?</span>
        {PITCH_CHOICES.map((c) => (
          <button
            key={c.level}
            type="button"
            aria-pressed={pitch === c.level}
            onClick={() => onPitch(c.level)}
            className="btn btn-sm btn-outline border-base-300 aria-pressed:border-primary aria-pressed:bg-primary/10 rounded-full font-semibold"
          >
            {c.label}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-caption text-base-content/70">Step 1 of {total}</p>
        <div className="flex flex-wrap gap-3">
          <button type="button" className="btn btn-outline" onClick={onTryFirst}>
            Let me try first
          </button>
          <button type="button" className="btn btn-primary" onClick={onExample}>
            Show me an example
          </button>
        </div>
      </div>
    </div>
  );
}
