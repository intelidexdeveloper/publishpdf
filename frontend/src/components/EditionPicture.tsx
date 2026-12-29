/** A small picture of each way a PDF can appear on the web (the upload's "How should the page
 *  look?" cards): "exact" is the printed page itself, every page as in the PDF, turned like a
 *  book; "web" is the same content rebuilt as a web page, with a menu, headings and cards, that
 *  reflows on a phone. Drawn, not screenshots: it shows the idea, never a real report. */
export default function EditionPicture({ kind }: { kind: "web" | "exact" }) {
  return (
    <span className="edition-pic" aria-hidden>
      {kind === "exact" ? <Exact /> : <Web />}
    </span>
  );
}

const line = (x: number, y: number, w: number, o = 0.28) => <rect x={x} y={y} width={w} height="3" rx="1.5" fill="currentColor" opacity={o} />;

function Exact() {
  return (
    <svg viewBox="0 0 240 120" width="100%" height="100%">
      <rect x="0" y="0" width="240" height="120" rx="10" fill="var(--surface-2)" />
      {/* the page behind, then the page itself: a printed page, as it is in the PDF */}
      <rect x="88" y="14" width="78" height="100" rx="3" fill="var(--surface)" stroke="var(--border)" transform="rotate(4 127 64)" />
      <g>
        <rect x="74" y="10" width="78" height="100" rx="3" fill="var(--surface)" stroke="var(--border)" />
        <rect x="74" y="10" width="78" height="22" rx="3" fill="var(--accent)" opacity=".85" />
        <rect x="82" y="17" width="40" height="4" rx="2" fill="#fff" />
        <rect x="82" y="24" width="26" height="3" rx="1.5" fill="#fff" opacity=".7" />
        <rect x="82" y="38" width="28" height="22" rx="2" fill="var(--accent)" opacity=".18" />
        {line(114, 39, 30)}{line(114, 45, 26)}{line(114, 51, 30)}{line(114, 57, 18)}
        {line(82, 66, 62)}{line(82, 72, 58)}{line(82, 78, 62)}{line(82, 84, 44)}
        {[0, 1, 2, 3].map((i) => <rect key={i} x={84 + i * 15} y={104 - [10, 16, 13, 20][i]} width="9" height={[10, 16, 13, 20][i]} fill="var(--accent)" opacity=".5" />)}
      </g>
      <text x="113" y="118" textAnchor="middle" fontSize="7" fill="currentColor" opacity=".55">1 / 12</text>
      {/* page-turn arrows */}
      <path d="M58 60 l-8 -7 v14 z" fill="currentColor" opacity=".35" />
      <path d="M182 60 l8 -7 v14 z" fill="currentColor" opacity=".35" />
    </svg>
  );
}

function Web() {
  return (
    <svg viewBox="0 0 240 120" width="100%" height="100%">
      <rect x="0" y="0" width="240" height="120" rx="10" fill="var(--surface-2)" />
      {/* a browser window: a menu down the side, a heading, text and cards that reflow */}
      <rect x="14" y="10" width="164" height="102" rx="6" fill="var(--surface)" stroke="var(--border)" />
      <rect x="14" y="10" width="164" height="13" rx="6" fill="var(--border)" opacity=".6" />
      {[0, 1, 2].map((i) => <circle key={i} cx={22 + i * 7} cy="16.5" r="2" fill="currentColor" opacity=".3" />)}
      <rect x="44" y="14" width="70" height="5" rx="2.5" fill="var(--surface)" />
      <rect x="20" y="29" width="30" height="77" rx="3" fill="var(--accent)" opacity=".08" />
      {[0, 1, 2, 3, 4].map((i) => line(24, 35 + i * 9, i === 1 ? 18 : 22, i === 1 ? 0.6 : 0.25))}
      <rect x="56" y="31" width="60" height="6" rx="3" fill="currentColor" opacity=".7" />
      {line(56, 42, 112)}{line(56, 48, 104)}{line(56, 54, 110)}
      {[0, 1, 2].map((i) => (
        <g key={i}>
          <rect x={56 + i * 38} y="62" width="34" height="26" rx="4" fill="var(--accent)" opacity=".12" />
          <rect x={61 + i * 38} y="67" width="14" height="6" rx="2" fill="var(--accent)" opacity=".7" />
          {line(61 + i * 38, 77, 22)}
        </g>
      ))}
      {line(56, 94, 108)}{line(56, 100, 90)}
      {/* the same page on a phone */}
      <rect x="190" y="22" width="40" height="80" rx="7" fill="var(--surface)" stroke="var(--border)" />
      <rect x="196" y="31" width="26" height="4" rx="2" fill="currentColor" opacity=".7" />
      {line(196, 39, 28)}{line(196, 44, 24)}{line(196, 49, 28)}
      <rect x="196" y="56" width="28" height="15" rx="3" fill="var(--accent)" opacity=".12" />
      <rect x="200" y="60" width="10" height="4" rx="2" fill="var(--accent)" opacity=".7" />
      <rect x="196" y="74" width="28" height="15" rx="3" fill="var(--accent)" opacity=".12" />
      <rect x="200" y="78" width="10" height="4" rx="2" fill="var(--accent)" opacity=".7" />
      {line(196, 93, 22)}
    </svg>
  );
}
