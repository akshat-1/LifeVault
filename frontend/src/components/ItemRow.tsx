import { motion } from "motion/react";
import type { Item } from "../api/types";
import { money } from "../lib/money";
import { agoLabel, dueLabel, urgency } from "../lib/time";
import { cx } from "../lib/util";
import { BucketGlyph } from "./Bucket";
import { IconRepeat } from "./Icons";
import { useUi } from "./ui";

const urgencyText = { overdue: "text-brick", soon: "text-saffron", later: "text-ink-soft", none: "text-ink-faint" };

export function ItemRow({ item, trailing, compact = false }: { item: Item; trailing?: React.ReactNode; compact?: boolean }) {
  const { openItem } = useUi();
  const done = item.status === "done";
  const u = done ? "none" : urgency(item.due_date);
  const when = done
    ? `Done ${agoLabel(item.completed_at)}`
    : item.due_date
      ? dueLabel(item.due_date)
      : item.status === "in_progress"
        ? "In progress"
        : item.status === "waiting"
          ? "Waiting"
          : "No date";
  return (
    <motion.li layout="position" className="group list-none">
      <div className={cx("flex items-center gap-3 rounded-xl px-2 transition hover:bg-paper-2/70", compact ? "py-1.5" : "py-2.5")}>
        <BucketGlyph bucket={item.bucket} done={done} size={compact ? 24 : 30} />
        <button
          type="button"
          className="min-w-0 flex-1 text-left"
          onClick={() => openItem(item.id)}
          data-testid="item-row"
        >
          <span className={cx("block truncate font-medium", done && item.bucket !== "win" && "text-ink-soft line-through decoration-ink-faint/50")}>{item.title}</span>
          <span className="flex min-w-0 items-center gap-2 overflow-hidden text-xs whitespace-nowrap">
            <span className={cx(urgencyText[u], u === "overdue" && "font-semibold")}>{when}</span>
            {item.recurrence !== "none" && (
              <span className="flex items-center gap-0.5 text-ink-faint"><IconRepeat size={11} />{item.recurrence}</span>
            )}
            {item.counterparty && <span className="truncate text-ink-faint">· {item.counterparty}</span>}
            {!compact && item.tags.slice(0, 2).map((t) => <span key={t} className="text-ink-faint">#{t}</span>)}
          </span>
        </button>
        {item.amount !== null && (
          <span className={cx("figure text-lg", item.direction === "receivable" ? "text-sage" : done ? "text-ink-faint" : "text-ink")}>
            {item.direction === "receivable" ? "+" : ""}
            {money(item.amount, item.currency)}
          </span>
        )}
        {trailing}
      </div>
    </motion.li>
  );
}
