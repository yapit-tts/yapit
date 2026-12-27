const CHIPS = [
  { page: "#f3e2c7", text: "#5b4636", accent: "#c8643c" },
  { page: "#0f2a3d", text: "#cfe0e6", accent: "#ff9478" },
  { page: "#e3ecdf", text: "#38503f", accent: "#3f8f63" },
  { page: "#33244a", text: "#dccff0", accent: "#f0b95a" },
  { page: "#f6dbe0", text: "#67394a", accent: "#b8456b" },
];

/** A fan of paint chips, each in the colours of a scheme somebody could wear. It opens once, as it comes. */
export function PaintChips({ className }: { className: string }) {
  return (
    <svg viewBox="0 0 76 62" aria-hidden className={className}>
      {CHIPS.map(({ page, text, accent }, i) => (
        <g
          key={page}
          className="animate-in duration-500 ease-out motion-reduce:animate-none"
          style={{ transform: `rotate(${(i - 2) * 21}deg)`, transformOrigin: "38px 56px" }}
        >
          <rect x="30" y="8" width="16" height="50" rx="3.5" fill={page} stroke="var(--border)" strokeWidth=".8" />
          <rect x="30" y="20" width="16" height="7" fill={accent} />
          <rect x="33" y="31" width="10" height="1.8" rx=".9" fill={text} opacity=".7" />
        </g>
      ))}
      <circle cx="38" cy="54" r="2.4" fill="var(--background)" stroke="var(--border)" />
    </svg>
  );
}
