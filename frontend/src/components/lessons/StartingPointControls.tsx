/** What a learner can do besides answer while Guru finds where to start (W7). Saying "I don't
 * know this yet" only moves the next question; it is never marked as a wrong answer. */
export function StartingPointControls({
  number,
  max,
  disabled,
  onUnknown,
  onBeginning,
}: {
  number: number;
  max: number;
  disabled: boolean;
  onUnknown: () => void;
  onBeginning: () => void;
}) {
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center justify-between gap-3 px-4 pb-2 sm:px-6">
      <p className="text-caption text-base-content/70">
        Question {number}, {max} at most
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          disabled={disabled}
          onClick={onBeginning}
        >
          Start from the beginning
        </button>
        <button
          type="button"
          className="btn btn-outline btn-sm"
          disabled={disabled}
          onClick={onUnknown}
        >
          I don't know this yet
        </button>
      </div>
    </div>
  );
}
