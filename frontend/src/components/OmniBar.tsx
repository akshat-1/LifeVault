import * as Dialog from "@radix-ui/react-dialog";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "../api/client";
import { parseText, useCreateItem, useItems } from "../api/hooks";
import type { ParseResult, ParseSpan } from "../api/types";
import { money } from "../lib/money";
import { dueLabel } from "../lib/time";
import { cx, isMac } from "../lib/util";
import { BucketChip, BucketGlyph, BUCKETS } from "./Bucket";
import { IconSearch } from "./Icons";
import { ItemRow } from "./ItemRow";
import { useUi } from "./ui";

/** Background-only marks: the glyphs come from the input itself, so nothing may shift them. */
const markTone: Record<ParseSpan["kind"], string> = {
  amount: "bg-saffron-wash",
  due_date: "bg-indigo-wash",
  recurrence: "bg-indigo-wash",
  tag: "bg-paper-2",
  status: "bg-sage-wash",
  counterparty: "bg-transparent underline decoration-saffron decoration-2 underline-offset-4",
};

const spanTone: Record<ParseSpan["kind"], string> = {
  amount: "bg-saffron-wash text-saffron",
  due_date: "bg-indigo-wash text-indigo",
  recurrence: "bg-indigo-wash text-indigo",
  tag: "bg-paper-2 text-ink-soft",
  status: "bg-sage-wash text-sage",
  counterparty: "underline decoration-saffron decoration-2 underline-offset-4",
};

/** The input text with parsed tokens highlighted in place. */
function Highlighted({ text, spans }: { text: string; spans: ParseSpan[] }) {
  const parts: React.ReactNode[] = [];
  let at = 0;
  for (const s of [...spans].sort((a, b) => a.start - b.start)) {
    if (s.start < at) continue;
    if (s.start > at) parts.push(<span key={`t${at}`}>{text.slice(at, s.start)}</span>);
    parts.push(
      <mark key={`s${s.start}`} className={cx("rounded text-transparent", markTone[s.kind])}>
        {text.slice(s.start, s.end)}
      </mark>,
    );
    at = s.end;
  }
  if (at < text.length) parts.push(<span key="tail">{text.slice(at)}</span>);
  return <>{parts}</>;
}

export function OmniBar({ open, onOpenChange, seed }: { open: boolean; onOpenChange: (o: boolean) => void; seed?: string }) {
  // Remounted (keyed) on every open, so initial state comes straight from the seed.
  const [text, setText] = useState(seed ?? "");
  const [result, setResult] = useState<ParseResult | null>(null);
  const [bucketOverride, setBucketOverride] = useState<ParseResult["bucket"] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const create = useCreateItem();
  const { toast, openItem } = useUi();
  const searching = text.startsWith("/") || text.startsWith("?");
  const query = searching ? text.slice(1).trim() : "";
  const results = useItems({ q: query, limit: 8 }, searching && query.length > 0);

  useEffect(() => {
    if (open) setTimeout(() => inputRef.current?.focus(), 30);
  }, [open]);

  const parsed = searching || !text.trim() ? null : result;
  useEffect(() => {
    if (searching || !text.trim()) return;
    const ctrl = new AbortController();
    const t = setTimeout(() => {
      parseText(text, ctrl.signal)
        .then(setResult)
        .catch(() => undefined);
    }, 120);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [text, searching]);

  const bucket = bucketOverride ?? parsed?.bucket ?? "work";
  const submit = async (asDone: boolean) => {
    if (!text.trim() || searching) return;
    setError(null);
    const body: Record<string, unknown> = { text: asDone && !/^\s*(done|finished|completed)\s*:/i.test(text) ? `done: ${text}` : text };
    if (bucketOverride) body.bucket = bucketOverride;
    try {
      const item = await create.mutateAsync(body);
      onOpenChange(false);
      toast({
        message: item.status === "done" ? `Logged: ${item.title}` : `Captured: ${item.title}`,
        action: { label: "Open", run: () => openItem(item.id) },
      });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    }
  };

  const pills = useMemo(() => {
    if (!parsed) return [];
    const p: { k: string; label: string; tone: string }[] = [];
    if (parsed.status === "done") p.push({ k: "status", label: "Done", tone: spanTone.status });
    if (parsed.amount !== null)
      p.push({ k: "amount", label: `${parsed.direction === "receivable" ? "Owed to you " : ""}${money(parsed.amount, parsed.currency)}`, tone: spanTone.amount });
    if (parsed.due_date) p.push({ k: "due", label: dueLabel(parsed.due_date), tone: spanTone.due_date });
    if (parsed.recurrence !== "none") p.push({ k: "rec", label: `Repeats ${parsed.recurrence}`, tone: spanTone.recurrence });
    if (parsed.counterparty) p.push({ k: "cp", label: parsed.counterparty, tone: "bg-paper-2 text-ink" });
    parsed.tags.forEach((t) => p.push({ k: `t${t}`, label: `#${t}`, tone: spanTone.tag }));
    return p;
  }, [parsed]);

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open && (
          <Dialog.Portal forceMount>
            <Dialog.Overlay asChild forceMount>
              <motion.div className="fixed inset-0 z-50 bg-ink/30 backdrop-blur-[3px]" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} />
            </Dialog.Overlay>
            <Dialog.Content asChild forceMount>
              <motion.div
                className="card fixed top-[9vh] left-1/2 z-50 w-[calc(100vw-1.5rem)] max-w-2xl -translate-x-1/2 overflow-hidden !rounded-[20px]"
                initial={{ opacity: 0, y: -10, scale: 0.985 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: -6, transition: { duration: 0.12 } }}
                transition={{ type: "spring", stiffness: 420, damping: 32 }}
              >
                <Dialog.Title className="sr-only">Capture or search</Dialog.Title>
                <Dialog.Description className="sr-only">Type naturally to capture, or start with / to search.</Dialog.Description>
                <div className="relative px-5 pt-5">
                  <div className="flex items-center gap-3">
                    {searching ? <IconSearch className="text-ink-faint" /> : <BucketGlyph bucket={bucket} size={30} />}
                    <div className="relative flex-1">
                      {/* highlight layer sits exactly under the transparent input text */}
                      <div aria-hidden className="pointer-events-none absolute inset-0 overflow-hidden text-lg whitespace-pre text-transparent">
                        {parsed && <Highlighted text={text} spans={parsed.spans} />}
                      </div>
                      <input
                        ref={inputRef}
                        value={text}
                        onChange={(e) => setText(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            void submit(e.metaKey || e.ctrlKey);
                          }
                        }}
                        aria-label="Capture or search"
                        placeholder="Rent ₹18,000 due 5th monthly #rent"
                        className="relative w-full bg-transparent text-lg outline-none placeholder:text-ink-faint"
                        spellCheck={false}
                        autoComplete="off"
                      />
                    </div>
                  </div>
                  {!searching && (
                    <div className="mt-3 flex min-h-8 flex-wrap items-center gap-1.5" data-testid="parse-pills">
                      <AnimatePresence initial={false}>
                        {pills.map((p) => (
                          <motion.span key={p.k} layout initial={{ opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, scale: 0.9 }} className={cx("pill", p.tone)}>
                            {p.label}
                          </motion.span>
                        ))}
                      </AnimatePresence>
                      {parsed && parsed.title && <span className="ml-1 truncate text-xs text-ink-faint">→ “{parsed.title}”</span>}
                    </div>
                  )}
                  {error && <p className="mt-2 text-sm text-brick" role="alert">{error}</p>}
                </div>

                {searching ? (
                  <div className="mt-2 max-h-[50vh] overflow-y-auto border-t hairline px-3 py-2 scroll-quiet">
                    {query && results.data?.length === 0 && <p className="px-2 py-4 text-sm text-ink-faint">Nothing matches “{query}”.</p>}
                    <ul>{results.data?.map((i) => <ItemRow key={i.id} item={i} compact />)}</ul>
                  </div>
                ) : (
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t hairline bg-paper-2/50 px-5 py-3">
                    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Bucket">
                      {BUCKETS.map((b) => (
                        <BucketChip key={b.id} bucket={b.id} active={bucket === b.id} onClick={() => setBucketOverride(b.id)} />
                      ))}
                    </div>
                    <div className="flex items-center gap-2">
                      <button className="btn btn-line !py-1.5 text-xs" onClick={() => void submit(true)} disabled={!text.trim() || create.isPending}>
                        Log done <kbd className="text-ink-faint">{isMac ? "⌘" : "Ctrl"}↵</kbd>
                      </button>
                      <button className="btn btn-ink !py-1.5 text-xs" onClick={() => void submit(false)} disabled={!text.trim() || create.isPending}>
                        Capture <kbd className="opacity-60">↵</kbd>
                      </button>
                    </div>
                  </div>
                )}
                <p className="px-5 pb-3 text-[11px] text-ink-faint">
                  {searching ? "Searching titles, notes, tags and people." : "Type naturally. Start with / to search."}
                </p>
              </motion.div>
            </Dialog.Content>
          </Dialog.Portal>
        )}
      </AnimatePresence>
    </Dialog.Root>
  );
}
