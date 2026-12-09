import { addDays, differenceInCalendarDays, startOfDay } from "date-fns";
import { useMemo, useState } from "react";
import { useItems } from "../api/hooks";
import type { Bucket, Item } from "../api/types";
import { BucketChip, BUCKETS } from "../components/Bucket";
import { ItemRow } from "../components/ItemRow";
import { Empty } from "../components/ui";
import { parse } from "../lib/time";
import { cx } from "../lib/util";

type Group = { id: string; label: string; tone: string; items: Item[] };

function groupItems(items: Item[], now = new Date()): Group[] {
  const groups: Group[] = [
    { id: "overdue", label: "Overdue", tone: "text-brick", items: [] },
    { id: "today", label: "Today", tone: "text-saffron", items: [] },
    { id: "week", label: "This week", tone: "text-ink", items: [] },
    { id: "later", label: "Later", tone: "text-ink-soft", items: [] },
    { id: "someday", label: "No date", tone: "text-ink-faint", items: [] },
  ];
  const weekEnd = addDays(startOfDay(now), 7);
  for (const i of items) {
    const d = parse(i.due_date);
    const g = !d ? 4 : d < now && differenceInCalendarDays(d, now) < 0 ? 0 : differenceInCalendarDays(d, now) === 0 ? 1 : d < weekEnd ? 2 : 3;
    groups[g]!.items.push(i);
  }
  for (const g of groups) g.items.sort((a, b) => (a.due_date ?? "~").localeCompare(b.due_date ?? "~"));
  return groups.filter((g) => g.items.length);
}

export function Stream() {
  const [bucket, setBucket] = useState<Bucket | null>(null);
  const [showDone, setShowDone] = useState(false);
  const [q, setQ] = useState("");
  const open = useItems({ bucket: bucket ?? undefined, q: q || undefined, limit: 500 });
  const groups = useMemo(() => groupItems((open.data ?? []).filter((i) => i.status !== "done")), [open.data]);
  const done = useMemo(
    () => (open.data ?? []).filter((i) => i.status === "done").sort((a, b) => (b.completed_at ?? "").localeCompare(a.completed_at ?? "")),
    [open.data],
  );

  return (
    <div>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="eyebrow">Stream</p>
          <h1 className="display text-4xl">Everything, by when it matters</h1>
        </div>
        <input className="field max-w-xs" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter items" />
      </div>
      <div className="mb-6 flex flex-wrap gap-1.5">
        <button className={cx("pill border", !bucket ? "border-transparent bg-ink text-paper" : "border-rule text-ink-soft")} onClick={() => setBucket(null)}>All</button>
        {BUCKETS.map((b) => <BucketChip key={b.id} bucket={b.id} active={bucket === b.id} onClick={() => setBucket(bucket === b.id ? null : b.id)} />)}
      </div>

      {groups.length === 0 && !open.isLoading && <Empty title={q ? `Nothing matches “${q}”.` : "Your stream is clear."} hint="Press Ctrl+K (or ⌘K) to capture something." />}

      <div className="space-y-8">
        {groups.map((g) => (
          <section key={g.id} className="grid gap-2 md:grid-cols-[9rem_1fr]">
            <h2 className={cx("display-quiet pt-2.5 text-lg italic md:text-right", g.tone)}>
              {g.label} <span className="num text-sm text-ink-faint not-italic">{g.items.length}</span>
            </h2>
            <ul className="card px-2 py-1 md:border-l-4" style={{ borderLeftColor: g.id === "overdue" ? "var(--color-brick)" : undefined }}>
              {g.items.map((i) => <ItemRow key={i.id} item={i} />)}
            </ul>
          </section>
        ))}

        {done.length > 0 && (
          <section className="grid gap-2 md:grid-cols-[9rem_1fr]">
            <button className="display-quiet pt-2.5 text-left text-lg text-ink-faint italic md:text-right" onClick={() => setShowDone((s) => !s)}>
              Done <span className="num text-sm not-italic">{done.length}</span> {showDone ? "▾" : "▸"}
            </button>
            {showDone ? <ul className="card px-2 py-1 opacity-90">{done.slice(0, 100).map((i) => <ItemRow key={i.id} item={i} />)}</ul> : <div />}
          </section>
        )}
      </div>
    </div>
  );
}
