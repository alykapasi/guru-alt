import type { Door } from "../../api/sse";
import { DOORS } from "./doorCopy";

/** The ways to begin (W9). Any of them can be ignored: the message box is always there. */
export function Doors({
  onPick,
  marked,
  chosen = null,
  disabled = false,
}: {
  onPick: (door: Door) => void;
  /** Whether there is a subject for an answer to count towards. */
  marked: boolean;
  chosen?: Door | null;
  disabled?: boolean;
}) {
  return (
    <ul className="grid gap-3 sm:grid-cols-2">
      {DOORS.filter((d) => marked || !d.marked).map((d) => (
        <li key={d.door}>
          <button
            type="button"
            aria-pressed={chosen === d.door}
            disabled={disabled}
            onClick={() => onPick(d.door)}
            className="bg-base-100 border-base-300 hover:border-primary aria-pressed:border-primary rounded-box flex h-full w-full flex-col gap-1 border p-4 text-left transition-colors"
          >
            <span className="text-body font-semibold">{d.label}</span>
            <span className="text-caption text-base-content/70">{d.hint}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}
