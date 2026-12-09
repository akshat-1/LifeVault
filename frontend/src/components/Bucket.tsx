import type { Bucket } from "../api/types";
import { cx } from "../lib/util";

export const BUCKETS: { id: Bucket; label: string; plural: string }[] = [
  { id: "bill", label: "Bill", plural: "Bills" },
  { id: "work", label: "Work", plural: "Work" },
  { id: "plan", label: "Plan", plural: "Plans" },
  { id: "win", label: "Win", plural: "Wins" },
];

export const bucketTone: Record<Bucket, { fg: string; wash: string }> = {
  bill: { fg: "text-saffron", wash: "bg-saffron-wash" },
  work: { fg: "text-indigo", wash: "bg-indigo-wash" },
  plan: { fg: "text-ink-soft", wash: "bg-paper-2" },
  win: { fg: "text-sage", wash: "bg-sage-wash" },
};

/** A small hand-drawn glyph per bucket: coin, square, compass, star. */
export function BucketGlyph({ bucket, size = 28, done = false }: { bucket: Bucket; size?: number; done?: boolean }) {
  const tone = bucketTone[bucket];
  return (
    <span
      className={cx("inline-grid shrink-0 place-items-center rounded-full", tone.wash, tone.fg, done && "opacity-70")}
      style={{ width: size, height: size }}
      aria-hidden
    >
      <svg width={size * 0.55} height={size * 0.55} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round">
        {bucket === "bill" && (<><circle cx="8" cy="8" r="5.5" /><path d="M6 5.5h4M6 7.5h4M8.5 7.5c0 1.6-1 2.5-2.5 2.5L9.5 12" /></>)}
        {bucket === "work" && <rect x="3" y="3" width="10" height="10" rx="2.5" />}
        {bucket === "plan" && (<><circle cx="8" cy="8" r="5.5" /><path d="m10.5 5.5-1.6 3.4-3.4 1.6 1.6-3.4 3.4-1.6Z" /></>)}
        {bucket === "win" && <path d="m8 2.8 1.6 3.3 3.6.5-2.6 2.5.6 3.6L8 11l-3.2 1.7.6-3.6-2.6-2.5 3.6-.5L8 2.8Z" />}
      </svg>
    </span>
  );
}

export function BucketChip({ bucket, active, onClick }: { bucket: Bucket; active: boolean; onClick: () => void }) {
  const tone = bucketTone[bucket];
  const label = BUCKETS.find((b) => b.id === bucket)!.label;
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cx("pill border transition", active ? cx(tone.wash, tone.fg, "border-transparent") : "border-rule text-ink-soft hover:text-ink")}
    >
      {label}
    </button>
  );
}
