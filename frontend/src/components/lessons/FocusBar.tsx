import { MathText } from "../content/MathText";
import { Link } from "react-router-dom";
import { X } from "lucide-react";

/** The top of a lesson in focus mode (docs/DESIGN.md "Lesson focus mode"): a way out, what
 * this is, and where in it the learner is. No rail, nothing else to click. */
export function FocusBar({
  title,
  exitTo,
  steps,
  current,
}: {
  title: string;
  exitTo: string;
  steps: string[];
  /** Index into `steps`; past it the spine is empty, before it filled. */
  current: number;
}) {
  return (
    <header className="bg-base-100 border-base-300 flex h-16 shrink-0 items-center gap-4 border-b px-3 sm:px-5">
      <Link
        to={exitTo}
        aria-label="Leave the lesson"
        title="Leave the lesson"
        className="hover:bg-base-200 rounded-field grid size-10 shrink-0 place-items-center"
      >
        <X size={20} aria-hidden />
      </Link>
      <p className="font-display min-w-0 flex-1 truncate text-[1.125rem] font-[750] sm:flex-none">
        <MathText>{title}</MathText>
      </p>
      <ol aria-label="Where you are" className="flex flex-1 items-center gap-1.5 sm:max-w-md">
        {steps.map((label, i) => (
          <li
            key={label}
            aria-current={i === current ? "step" : undefined}
            className="flex min-w-0 flex-1 flex-col gap-1"
          >
            <span
              className={`h-1.5 rounded-full ${
                i < current ? "bg-primary" : i === current ? "bg-accent" : "bg-base-300"
              }`}
            />
            <span
              className={`text-caption hidden truncate lg:block ${
                i === current ? "text-base-content font-semibold" : "text-base-content/70"
              }`}
            >
              {label}
            </span>
          </li>
        ))}
      </ol>
    </header>
  );
}
