import { motion } from "motion/react";
import { useDigest } from "../api/hooks";
import type { Item } from "../api/types";
import { ItemRow } from "../components/ItemRow";
import { Empty, useUi } from "../components/ui";
import { money } from "../lib/money";
import { greeting } from "../lib/time";
import { cx } from "../lib/util";

function Card({ title, kicker, accent, children, delay }: { title: string; kicker: React.ReactNode; accent: string; children: React.ReactNode; delay: number }) {
  return (
    <motion.section
      initial={{ opacity: 0, y: 14 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay, type: "spring", stiffness: 260, damping: 28 }}
      className="card relative overflow-hidden p-5"
    >
      <span className={cx("absolute inset-x-0 top-0 h-1", accent)} aria-hidden />
      <header className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="display text-xl">{title}</h2>
        <span className="text-xs text-ink-faint">{kicker}</span>
      </header>
      {children}
    </motion.section>
  );
}

const List = ({ items, empty }: { items: Item[]; empty: React.ReactNode }) =>
  items.length ? <ul className="-mx-2">{items.map((i) => <ItemRow key={i.id} item={i} compact />)}</ul> : <>{empty}</>;

export function Pulse() {
  const { data, isLoading } = useDigest();
  const { openCapture } = useUi();
  if (isLoading || !data) return <div className="grid gap-5 lg:grid-cols-3">{[0, 1, 2].map((i) => <div key={i} className="card h-64 animate-pulse" />)}</div>;

  const money_soon = [...data.overdue_bills, ...data.bills_due_soon];
  const pending = data.pending_this_month;
  const { overdue, due_soon, focus } = data.counts;
  const headline =
    overdue > 0
      ? `${overdue} bill${overdue > 1 ? "s" : ""} overdue.`
      : due_soon > 0
        ? `${due_soon} bill${due_soon > 1 ? "s" : ""} due in the next three days.`
        : focus > 0
          ? `Money’s calm. ${focus} thing${focus > 1 ? "s" : ""} need${focus > 1 ? "" : "s"} focus.`
          : "Nothing urgent. A good day to ship something.";

  return (
    <div>
      <div className="mb-8">
        <p className="eyebrow">{greeting()}</p>
        <h1 className="display mt-1 max-w-3xl text-4xl leading-[1.08] sm:text-5xl" data-testid="pulse-headline">{headline}</h1>
        {pending.length > 0 && (
          <p className="mt-3 text-ink-soft">
            Still to pay this month:{" "}
            {pending.map((p, i) => (
              <span key={p.currency}>
                {i > 0 && " + "}
                <span className="figure text-xl text-ink">{money(p.amount, p.currency)}</span>
              </span>
            ))}
          </p>
        )}
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Money soon" kicker={overdue ? <span className="font-semibold text-brick">{overdue} overdue</span> : "next 3 days"} accent={overdue ? "bg-brick" : "bg-saffron"} delay={0}>
          <List items={money_soon} empty={<Empty title="No bills due soon." hint={<button className="underline" onClick={() => openCapture("Electricity ₹2,400 due ")}>Add a bill</button>} />} />
          {data.owed_to_me.length > 0 && (
            <div className="mt-4 border-t hairline pt-3">
              <p className="eyebrow mb-1">Owed to you</p>
              <List items={data.owed_to_me} empty={null} />
            </div>
          )}
        </Card>
        <Card title="Focus" kicker="high priority, this week" accent="bg-indigo" delay={0.06}>
          <List items={data.focus_work} empty={<Empty title="No high-priority work." hint="Mark something high priority to see it here." />} />
        </Card>
        <Card title="Recent wins" kicker="last 7 days" accent="bg-sage" delay={0.12}>
          <List items={data.recent_wins} empty={<Empty title="Nothing logged yet this week." hint={<button className="underline" onClick={() => openCapture("done: ")}>Log a win</button>} />} />
        </Card>
      </div>
    </div>
  );
}
