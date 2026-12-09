import { addDays, format, startOfWeek, subDays, subWeeks } from "date-fns";
import { useMemo, useState } from "react";
import { ApiError, qs, request } from "../api/client";
import { useItems, usePayments } from "../api/hooks";
import type { Bucket } from "../api/types";
import { bucketTone } from "../components/Bucket";
import { ItemRow } from "../components/ItemRow";
import { Empty, Modal, useUi } from "../components/ui";
import { money } from "../lib/money";
import { parse } from "../lib/time";
import { copyText, cx, downloadBlob } from "../lib/util";

const WEEKS = 52;

function Heatmap({ counts }: { counts: Map<string, number> }) {
  const today = new Date();
  const start = startOfWeek(subWeeks(today, WEEKS - 1), { weekStartsOn: 1 });
  const cell = 12;
  const gap = 3;
  const max = Math.max(1, ...counts.values());
  const days: { x: number; y: number; key: string; n: number; date: Date }[] = [];
  for (let w = 0; w < WEEKS; w++)
    for (let d = 0; d < 7; d++) {
      const date = addDays(start, w * 7 + d);
      if (date > today) continue;
      const key = format(date, "yyyy-MM-dd");
      days.push({ x: w * (cell + gap), y: d * (cell + gap), key, n: counts.get(key) ?? 0, date });
    }
  const months = Array.from({ length: WEEKS }, (_, w) => addDays(start, w * 7)).map((d, w) => ({ w, d })).filter(({ d, w }) => w === 0 || d.getDate() <= 7);
  return (
    <div className="overflow-x-auto scroll-quiet">
      <svg width={WEEKS * (cell + gap) + 24} height={7 * (cell + gap) + 22} role="img" aria-label="Completions over the last year">
        <g transform="translate(24,18)">
          {months.map(({ w, d }) => (
            <text key={w} x={w * (cell + gap)} y={-6} className="fill-ink-faint text-[10px]">{format(d, "MMM")}</text>
          ))}
          {["Mon", "Wed", "Fri"].map((l, i) => (
            <text key={l} x={-24} y={(i * 2) * (cell + gap) + 10} className="fill-ink-faint text-[9px]">{l}</text>
          ))}
          {days.map((c) => {
            const t = c.n / max;
            return (
              <rect key={c.key} x={c.x} y={c.y} width={cell} height={cell} rx={3}
                fill={c.n ? `color-mix(in oklab, var(--color-sage) ${Math.round(25 + t * 75)}%, var(--color-paper-2))` : "var(--color-paper-2)"}
              >
                <title>{`${format(c.date, "EEE d MMM")}: ${c.n} done`}</title>
              </rect>
            );
          })}
        </g>
      </svg>
    </div>
  );
}

function MonthlyBars() {
  const { data } = usePayments();
  const rows = useMemo(() => {
    const totals = (data?.monthly_totals ?? []).filter((m) => m.currency === "INR" || data?.monthly_totals.every((x) => x.currency === m.currency));
    return totals.slice(-12);
  }, [data]);
  if (!rows.length) return <Empty title="No payments logged yet." hint="Paying a bill adds it to the ledger." />;
  const max = Math.max(...rows.map((r) => r.total));
  return (
    <div className="flex h-40 items-end gap-2">
      {rows.map((r) => (
        <div key={`${r.month}${r.currency}`} className="flex flex-1 flex-col items-center gap-1">
          <span className="num text-[10px] text-ink-faint">{money(r.total, r.currency, { compact: true })}</span>
          <div className="w-full rounded-t-md bg-saffron/80" style={{ height: `${Math.max(4, (r.total / max) * 110)}px` }} title={`${r.payments} payments`} />
          <span className="text-[10px] text-ink-faint">{format(new Date(`${r.month}-01T00:00:00`), "MMM")}</span>
        </div>
      ))}
    </div>
  );
}

function ExportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const [style, setStyle] = useState<"standup" | "weekly" | "brag">("weekly");
  const [text, setText] = useState("");
  const { toast } = useUi();
  const ranges = { standup: 1, weekly: 7, brag: 90 };
  const load = async (s: typeof style) => {
    setStyle(s);
    try {
      const now = new Date();
      const md = await request<string>(`/api/export/markdown${qs({ style: s, from: subDays(now, ranges[s]).toISOString(), to: now.toISOString() })}`);
      setText(md);
    } catch (e) {
      toast({ message: e instanceof ApiError ? e.message : "Export failed", tone: "error" });
    }
  };
  return (
    <Modal open={open} onOpenChange={(o) => { onOpenChange(o); if (o) void load(style); }} title="Export as Markdown" description="Plain text you can paste into a standup, review or brag doc." wide>
      <div className="mb-3 flex gap-1.5">
        {(["standup", "weekly", "brag"] as const).map((s) => (
          <button key={s} className={cx("pill border", style === s ? "border-transparent bg-ink text-paper" : "border-rule text-ink-soft")} onClick={() => void load(s)}>
            {s === "standup" ? "Standup (1 day)" : s === "weekly" ? "Weekly review" : "Brag doc (90 days)"}
          </button>
        ))}
      </div>
      <textarea readOnly value={text} className="field h-72 font-mono text-xs" aria-label="Markdown export" />
      <div className="mt-4 flex justify-end gap-2">
        <button className="btn btn-line" onClick={() => downloadBlob(new Blob([text], { type: "text/markdown" }), `lifevault-${style}-${format(new Date(), "yyyy-MM-dd")}.md`)}>Download .md</button>
        <button className="btn btn-ink" onClick={async () => toast({ message: (await copyText(text)) ? "Copied to clipboard" : "Copy failed" })}>Copy</button>
      </div>
    </Modal>
  );
}

export function DoneVault() {
  const done = useItems({ status: "done", limit: 1000 });
  const [bucket, setBucket] = useState<Bucket | "all">("all");
  const [exporting, setExporting] = useState(false);
  const items = useMemo(() => done.data ?? [], [done.data]);
  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const i of items) {
      const d = parse(i.completed_at);
      if (d) m.set(format(d, "yyyy-MM-dd"), (m.get(format(d, "yyyy-MM-dd")) ?? 0) + 1);
    }
    return m;
  }, [items]);
  const byBucket = useMemo(() => {
    const m: Record<Bucket, number> = { bill: 0, work: 0, plan: 0, win: 0 };
    for (const i of items) m[i.bucket]++;
    return m;
  }, [items]);
  const shown = items
    .filter((i) => bucket === "all" || i.bucket === bucket)
    .sort((a, b) => (b.completed_at ?? "").localeCompare(a.completed_at ?? ""))
    .slice(0, 60);

  return (
    <div>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="eyebrow">Done Vault</p>
          <h1 className="display text-4xl">
            <span className="figure">{items.length}</span> things finished
          </h1>
        </div>
        <button className="btn btn-ink" onClick={() => setExporting(true)} data-testid="export-markdown">Export Markdown</button>
      </div>

      <section className="card mb-5 p-5">
        <h2 className="eyebrow mb-3">The last year</h2>
        <Heatmap counts={counts} />
      </section>

      <div className="mb-8 grid gap-5 lg:grid-cols-[2fr_3fr]">
        <section className="card p-5">
          <h2 className="eyebrow mb-3">Paid per month</h2>
          <MonthlyBars />
        </section>
        <section className="card p-5">
          <h2 className="eyebrow mb-3">By bucket</h2>
          <div className="grid grid-cols-4 gap-3">
            {(Object.keys(byBucket) as Bucket[]).map((b) => (
              <button key={b} onClick={() => setBucket(bucket === b ? "all" : b)} className={cx("rounded-xl p-3 text-left transition", bucketTone[b].wash, bucket === b && "ring-2 ring-ink/30")}>
                <span className={cx("figure block text-3xl", bucketTone[b].fg)}>{byBucket[b]}</span>
                <span className="text-xs text-ink-soft capitalize">{b === "win" ? "wins" : b === "bill" ? "bills" : b}</span>
              </button>
            ))}
          </div>
        </section>
      </div>

      <section>
        <h2 className="display-quiet mb-2 text-lg text-ink-soft italic">Recently finished</h2>
        {shown.length ? <ul className="card px-2 py-1">{shown.map((i) => <ItemRow key={i.id} item={i} />)}</ul> : <Empty title="Nothing finished yet." hint="Start an entry with “done:” to log a win." />}
      </section>
      <ExportDialog open={exporting} onOpenChange={setExporting} />
    </div>
  );
}
