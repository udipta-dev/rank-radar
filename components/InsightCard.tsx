import Link from "next/link";
import type { ReactNode } from "react";

type Props = {
  text: string | undefined | null;
  generatedAt?: string;
  // Tracked coin symbols (nameMap keys). Matches in the note are highlighted and
  // linked to the coin page so the names stand out from the prose.
  symbols?: string[];
};

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Exact, case-sensitive symbol matches only, so prose words ("move", "pump") never
// match tokens named MOVE / PUMP. One-letter symbols (A, O, S...) are skipped:
// too likely to be ordinary words. Longest first so "BTCB" wins over "BTC".
function highlight(text: string, symbols?: string[]): ReactNode {
  const list = (symbols ?? []).filter((s) => s.length >= 2).sort((a, b) => b.length - a.length);
  if (!list.length) return text;
  const re = new RegExp(`(?<![A-Za-z0-9])(${list.map(escapeRe).join("|")})(?![A-Za-z0-9])`, "g");
  // split() with one capture group puts the matched symbols at odd indices
  return text.split(re).map((part, i) =>
    i % 2 === 1 ? (
      <Link
        key={i}
        href={`/coin/${encodeURIComponent(part)}`}
        className="font-mono font-semibold text-[var(--coin)] hover:underline"
      >
        {part}
      </Link>
    ) : (
      part
    ),
  );
}

/**
 * Renders an AI-generated analyst note. Conditionally rendered only if the
 * text string is non-empty, so missing/failed-generation insights silently
 * disappear from the page rather than showing an empty box.
 */
export default function InsightCard({ text, generatedAt, symbols }: Props) {
  if (!text || !text.trim()) return null;

  // generatedAt is a UTC ISO string (…Z). Slice the parts directly rather than
  // going through Date() so the rendering server's local timezone can't shift
  // the displayed time. -> "2026-06-05 17:48 UTC"
  const day = generatedAt ? generatedAt.slice(0, 10) : "";
  const hm = generatedAt ? generatedAt.slice(11, 16) : "";
  const stamp = day ? (hm ? `Updated ${day} ${hm} UTC` : `Updated ${day}`) : "";

  return (
    <section
      aria-label="Analyst note"
      className="border border-[var(--border)] bg-[var(--bg-elev)] rounded-lg p-4 border-l-4 border-l-[var(--accent)]"
    >
      <div className="flex items-baseline justify-between mb-2">
        <span className="text-xs uppercase tracking-wider text-[var(--accent)] font-mono">
          Analyst note
        </span>
        {stamp && (
          <span className="text-xs text-[var(--fg-dim)] font-mono">{stamp}</span>
        )}
      </div>
      <p className="text-sm leading-relaxed text-[var(--fg)] whitespace-pre-wrap">
        {highlight(text, symbols)}
      </p>
    </section>
  );
}
