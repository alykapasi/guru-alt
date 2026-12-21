import type { ReactNode } from "react";

/** A small mastery ring (docs/DESIGN.md): a line-coloured track with a blue arc for `share`
 * (0–1). `dashed` marks something not started. What sits inside is the caller's. Decorative:
 * the surrounding link or label carries the meaning. */
export function Ring({
  share,
  size = 40,
  dashed = false,
  done = false,
  weak = false,
  children,
}: {
  share: number;
  size?: number;
  dashed?: boolean;
  /** Mastered: the arc turns success green. */
  done?: boolean;
  /** Measured, and more often wrong than right: the arc turns to the warning colour. */
  weak?: boolean;
  children?: ReactNode;
}) {
  const stroke = 3.5;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  return (
    <span
      aria-hidden
      className="relative inline-grid shrink-0 place-items-center"
      style={{ width: size, height: size }}
    >
      <svg width={size} height={size} className="absolute inset-0 -rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          strokeDasharray={dashed ? "3 4" : undefined}
          className="stroke-base-300"
        />
        {share > 0 && (
          <circle
            cx={size / 2}
            cy={size / 2}
            r={r}
            fill="none"
            strokeWidth={stroke}
            strokeLinecap="round"
            strokeDasharray={c}
            strokeDashoffset={c * (1 - Math.min(share, 1))}
            className={`${done ? "stroke-success" : weak ? "stroke-warning" : "stroke-primary"} transition-[stroke-dashoffset] duration-500`}
          />
        )}
      </svg>
      <span className="font-display text-[0.875rem] leading-none font-[750]">{children}</span>
    </span>
  );
}
