/** Guru's mark: a lower-case g in the title face on a blue tile. */
export function Mark({ size = 40 }: { size?: number }) {
  return (
    <span
      aria-hidden
      className="bg-primary text-primary-content font-display grid shrink-0 place-items-center font-[850]"
      style={{
        width: size,
        height: size,
        borderRadius: size * 0.32,
        fontSize: size * 0.6,
        lineHeight: 1,
      }}
    >
      <span className="-translate-y-[0.06em]">g</span>
    </span>
  );
}

/** The mark with the name beside it, for pages without the rail. */
export function Logo() {
  return (
    <span className="flex items-center gap-2.5">
      <Mark size={32} />
      <span className="font-display text-base-content text-[1.375rem] leading-none font-[850]">
        Guru
      </span>
    </span>
  );
}
