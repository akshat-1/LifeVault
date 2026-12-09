import { AnimatePresence, motion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { ApiError, request } from "../api/client";
import { useDeleteAttachment, useDeleteItem, useItem, usePatchItem, usePay, useRestoreItem, useUpload } from "../api/hooks";
import type { Attachment, ItemDetail, Priority, Recurrence, Status } from "../api/types";
import { formatBytes, money } from "../lib/money";
import { agoLabel, dueLabel, fromDateInput, fullDate, toDateInput, urgency } from "../lib/time";
import { cx, downloadBlob } from "../lib/util";
import { BucketChip, BucketGlyph, BUCKETS } from "./Bucket";
import { IconCheck, IconClip, IconDownload, IconFile, IconRepeat, IconTrash, IconX } from "./Icons";
import { Confirm, Field, Sheet, useUi } from "./ui";

const STATUSES: { id: Status; label: string }[] = [
  { id: "pending", label: "To do" },
  { id: "in_progress", label: "Doing" },
  { id: "waiting", label: "Waiting" },
  { id: "done", label: "Done" },
];
const RECURRENCES: Recurrence[] = ["none", "weekly", "monthly", "quarterly", "yearly"];
const PRIORITIES: Priority[] = ["low", "medium", "high"];

/** Fetch verified attachment bytes into memory; previews use short-lived object URLs. */
async function fetchAttachment(a: Attachment): Promise<Blob> {
  const res = await request<Response>(`/api/attachments/${a.id}`, { raw: true });
  return res.blob();
}

function AttachmentTile({ att, onDelete }: { att: Attachment; onDelete: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  const previewable = att.mime_type.startsWith("image/") && att.raw_size_bytes < 8 * 1048576;
  useEffect(() => {
    if (!previewable) return;
    let revoked = false;
    let objectUrl: string | null = null;
    fetchAttachment(att)
      .then((b) => {
        if (revoked) return;
        objectUrl = URL.createObjectURL(b);
        setUrl(objectUrl);
      })
      .catch(() => undefined);
    return () => {
      revoked = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [att, previewable]);

  const open = async () => {
    const blob = await fetchAttachment(att);
    if (att.mime_type === "application/pdf" || att.mime_type.startsWith("image/")) {
      const u = URL.createObjectURL(blob);
      window.open(u, "_blank", "noopener");
      setTimeout(() => URL.revokeObjectURL(u), 60_000);
    } else downloadBlob(blob, att.file_name);
  };

  return (
    <li className="group relative flex items-center gap-3 rounded-xl border border-rule bg-paper/60 p-2" data-testid="attachment">
      <button onClick={() => void open()} className="grid h-12 w-12 shrink-0 place-items-center overflow-hidden rounded-lg bg-paper-2 text-ink-soft" aria-label={`Open ${att.file_name}`}>
        {url ? <img src={url} alt="" className="h-full w-full object-cover" /> : <IconFile size={20} />}
      </button>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{att.file_name}</p>
        <p className="text-xs text-ink-faint">
          {formatBytes(att.raw_size_bytes)}
          {att.compression === "zstd" && ` · stored ${formatBytes(att.stored_size_bytes)}`} · {agoLabel(att.added_at)}
        </p>
      </div>
      <button className="btn btn-ghost !p-2" aria-label="Download" onClick={() => void fetchAttachment(att).then((b) => downloadBlob(b, att.file_name))}>
        <IconDownload size={16} />
      </button>
      <button className="btn btn-ghost !p-2 opacity-0 group-hover:opacity-100 focus:opacity-100" aria-label="Remove attachment" onClick={onDelete}>
        <IconX size={16} />
      </button>
    </li>
  );
}

function PayPanel({ item, onDone }: { item: ItemDetail; onDone: () => void }) {
  const pay = usePay();
  const { toast } = useUi();
  const [amount, setAmount] = useState(item.amount ? String(item.amount) : "");
  const [method, setMethod] = useState("");
  const recurring = item.recurrence !== "none";
  const submit = async () => {
    try {
      const res = await pay.mutateAsync({ id: item.id, body: { amount: amount ? Number(amount) : undefined, method: method || undefined } });
      toast({
        message: recurring ? `Paid. Next due ${dueLabel(res.item.due_date).replace(/^Due /, "")}` : "Paid and settled",
        tone: "ok",
      });
      onDone();
    } catch (e) {
      toast({ message: e instanceof ApiError ? e.message : "Payment failed", tone: "error" });
    }
  };
  return (
    <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} className="overflow-hidden">
      <div className="mt-3 grid gap-3 rounded-xl border border-saffron/40 bg-saffron-wash/50 p-4 sm:grid-cols-2">
        <Field label={`Amount (${item.currency})`}>
          <input className="field num" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} aria-label="Payment amount" />
        </Field>
        <Field label="Method">
          <input className="field" placeholder="UPI, card, cash…" value={method} onChange={(e) => setMethod(e.target.value)} />
        </Field>
        <p className="text-xs text-ink-soft sm:col-span-2">
          {recurring ? (
            <>Logs the payment and rolls the due date forward ({item.recurrence}).</>
          ) : (
            <>Logs the payment and marks this bill settled.</>
          )}
        </p>
        <div className="flex justify-end gap-2 sm:col-span-2">
          <button className="btn btn-ghost" onClick={onDone}>Cancel</button>
          <button className="btn btn-ink" onClick={() => void submit()} disabled={pay.isPending || !(Number(amount) > 0)} data-testid="confirm-pay">
            Confirm payment
          </button>
        </div>
      </div>
    </motion.div>
  );
}

function Detail({ item, onClose }: { item: ItemDetail; onClose: () => void }) {
  const patch = usePatchItem();
  const del = useDeleteItem();
  const restore = useRestoreItem();
  const upload = useUpload();
  const delAtt = useDeleteAttachment();
  const { toast } = useUi();
  const [title, setTitle] = useState(item.title);
  const [notes, setNotes] = useState(item.notes);
  const [tags, setTags] = useState(item.tags.join(" "));
  const [paying, setPaying] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const save = (fields: Record<string, unknown>) =>
    patch.mutateAsync({ id: item.id, patch: fields }).catch((e) => toast({ message: e instanceof ApiError ? e.message : "Could not save", tone: "error" }));

  const uploadFiles = async (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      try {
        await upload.mutateAsync({ itemId: item.id, file });
        toast({ message: `Attached ${file.name}` });
      } catch (e) {
        toast({ message: e instanceof ApiError ? e.message : `Could not attach ${file.name}`, tone: "error" });
      }
    }
  };

  const isBill = item.bucket === "bill";
  const done = item.status === "done";
  const u = done ? "none" : urgency(item.due_date);

  return (
    <div
      className="relative flex min-h-full flex-col"
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        if (e.dataTransfer.files.length) void uploadFiles(e.dataTransfer.files);
      }}
    >
      <header className="sticky top-0 z-10 flex items-center gap-3 border-b hairline bg-card/95 px-6 py-4 backdrop-blur">
        <BucketGlyph bucket={item.bucket} size={34} done={done} />
        <div className="flex flex-wrap gap-1.5">
          {BUCKETS.map((b) => (
            <BucketChip key={b.id} bucket={b.id} active={item.bucket === b.id} onClick={() => void save({ bucket: b.id })} />
          ))}
        </div>
        <button className="btn btn-ghost ml-auto !p-2" onClick={onClose} aria-label="Close">
          <IconX size={18} />
        </button>
      </header>

      <div className="flex-1 space-y-6 px-6 py-5">
        {item.deleted_at && (
          <div className="flex items-center justify-between rounded-xl bg-brick-wash px-4 py-3 text-sm text-brick">
            Deleted {agoLabel(item.deleted_at)}.
            <button className="btn btn-line !py-1" onClick={() => void restore.mutateAsync(item.id)}>Restore</button>
          </div>
        )}

        <div>
          <textarea
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            onBlur={() => title.trim() && title !== item.title && void save({ title: title.trim() })}
            rows={1}
            aria-label="Title"
            className="display field-sizing-content w-full resize-none bg-transparent text-3xl leading-tight outline-none"
          />
          <p className={cx("mt-1 text-sm", u === "overdue" ? "font-semibold text-brick" : u === "soon" ? "text-saffron" : "text-ink-soft")}>
            {done ? `Done ${agoLabel(item.completed_at)}` : dueLabel(item.due_date)}
            {item.recurrence !== "none" && (
              <span className="ml-2 inline-flex items-center gap-1 text-ink-faint"><IconRepeat size={12} /> {item.recurrence}</span>
            )}
          </p>
        </div>

        {isBill && item.amount !== null && (
          <div className="perforated rounded-xl border border-rule bg-paper-2/60 py-4 pr-4 pl-6">
            <div className="flex items-end justify-between gap-4">
              <div>
                <p className="eyebrow">{item.direction === "receivable" ? "Owed to you" : "Amount"}{item.counterparty ? ` · ${item.counterparty}` : ""}</p>
                <p className={cx("figure text-4xl", item.direction === "receivable" && "text-sage")}>{money(item.amount, item.currency)}</p>
              </div>
              {!done && !item.deleted_at && (
                <button className="btn btn-ink" onClick={() => setPaying((p) => !p)} data-testid="pay">
                  <IconCheck size={16} /> {item.direction === "receivable" ? "Received" : "Pay"}
                </button>
              )}
            </div>
            <AnimatePresence>{paying && <PayPanel item={item} onDone={() => setPaying(false)} />}</AnimatePresence>
          </div>
        )}

        <div className="grid grid-cols-2 gap-4">
          <Field label="Status">
            <select className="field" value={item.status} onChange={(e) => void save({ status: e.target.value })}>
              {STATUSES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </Field>
          <Field label="Due">
            <input type="date" className="field" value={toDateInput(item.due_date)} onChange={(e) => void save({ due_date: fromDateInput(e.target.value) })} />
          </Field>
          <Field label="Repeats">
            <select className="field" value={item.recurrence} onChange={(e) => void save({ recurrence: e.target.value })}>
              {RECURRENCES.map((r) => <option key={r} value={r}>{r === "none" ? "Never" : r[0]!.toUpperCase() + r.slice(1)}</option>)}
            </select>
          </Field>
          <Field label="Priority">
            <select className="field" value={item.priority} onChange={(e) => void save({ priority: e.target.value })}>
              {PRIORITIES.map((p) => <option key={p} value={p}>{p[0]!.toUpperCase() + p.slice(1)}</option>)}
            </select>
          </Field>
          {isBill && (
            <>
              <Field label="Amount">
                <input
                  className="field num"
                  inputMode="decimal"
                  defaultValue={item.amount ?? ""}
                  key={`amt${item.amount}`}
                  onBlur={(e) => {
                    const v = e.target.value.trim();
                    const n = v ? Number(v) : null;
                    if (n !== item.amount && (n === null || n >= 0)) void save({ amount: n });
                  }}
                />
              </Field>
              <Field label="Who">
                <input className="field" defaultValue={item.counterparty ?? ""} key={`cp${item.counterparty}`} onBlur={(e) => e.target.value !== (item.counterparty ?? "") && void save({ counterparty: e.target.value || null })} />
              </Field>
            </>
          )}
        </div>

        <Field label="Tags" hint="Separate with spaces">
          <input className="field" value={tags} onChange={(e) => setTags(e.target.value)} onBlur={() => {
            const next = tags.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean);
            if (next.join(" ") !== item.tags.join(" ")) void save({ tags: next });
          }} />
        </Field>

        <Field label="Notes">
          <textarea className="field min-h-28" value={notes} onChange={(e) => setNotes(e.target.value)} onBlur={() => notes !== item.notes && void save({ notes })} placeholder="Anything worth remembering…" />
        </Field>

        <section>
          <div className="mb-2 flex items-center justify-between">
            <h3 className="eyebrow">Attachments</h3>
            <button className="btn btn-line !py-1 text-xs" onClick={() => fileRef.current?.click()} disabled={upload.isPending}>
              <IconClip size={14} /> {upload.isPending ? "Encrypting…" : "Attach"}
            </button>
            <input ref={fileRef} type="file" multiple hidden data-testid="file-input" onChange={(e) => {
              if (e.target.files) void uploadFiles(e.target.files);
              e.target.value = "";
            }} />
          </div>
          {item.attachments.length ? (
            <ul className="space-y-2">
              {item.attachments.map((a) => (
                <AttachmentTile key={a.id} att={a} onDelete={() => void delAtt.mutateAsync(a.id)} />
              ))}
            </ul>
          ) : (
            <p className="rounded-xl border border-dashed border-rule px-4 py-5 text-center text-sm text-ink-faint">
              Drop receipts, PDFs or photos here. They’re stored inside the encrypted vault.
            </p>
          )}
        </section>

        {item.payments.length > 0 && (
          <section>
            <h3 className="eyebrow mb-2">Ledger</h3>
            <ul className="divide-y divide-rule rounded-xl border border-rule" data-testid="ledger">
              <AnimatePresence initial={false}>
                {item.payments.map((p) => (
                  <motion.li key={p.id} layout initial={{ opacity: 0, y: -6, backgroundColor: "var(--color-sage-wash)" }} animate={{ opacity: 1, y: 0, backgroundColor: "rgba(0,0,0,0)" }} transition={{ duration: 0.8 }} className="flex items-center justify-between px-4 py-2.5 text-sm">
                    <span>
                      <span className="font-medium">{fullDate(p.paid_at)}</span>
                      {p.method && <span className="text-ink-faint"> · {p.method}</span>}
                    </span>
                    <span className="figure text-base">{money(p.amount, p.currency)}</span>
                  </motion.li>
                ))}
              </AnimatePresence>
            </ul>
          </section>
        )}

        <p className="text-xs text-ink-faint">Created {fullDate(item.created_at)} · updated {agoLabel(item.updated_at)}</p>
      </div>

      {!item.deleted_at && (
        <footer className="sticky bottom-0 flex items-center justify-between border-t hairline bg-card/95 px-6 py-3 backdrop-blur">
          <button className="btn btn-ghost text-brick" onClick={() => setConfirmDelete(true)}>
            <IconTrash size={16} /> Delete
          </button>
          {!done ? (
            <button className="btn btn-line" onClick={() => void save({ status: "done" })}>
              <IconCheck size={16} /> Mark done
            </button>
          ) : (
            <button className="btn btn-line" onClick={() => void save({ status: "pending" })}>Reopen</button>
          )}
        </footer>
      )}

      {dragging && (
        <div className="pointer-events-none absolute inset-3 grid place-items-center rounded-2xl border-2 border-dashed border-indigo bg-indigo-wash/80 text-indigo">
          <p className="display text-2xl">Drop to attach</p>
        </div>
      )}

      <Confirm
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title="Delete this item?"
        body={<>“{item.title}” moves out of your lists. You can undo right away, and it stays recoverable until the tombstone expires.</>}
        confirmLabel="Delete"
        danger
        busy={del.isPending}
        onConfirm={async () => {
          await del.mutateAsync(item.id);
          setConfirmDelete(false);
          onClose();
          toast({ message: `Deleted “${item.title}”`, action: { label: "Undo", run: () => void restore.mutateAsync(item.id) } });
        }}
      />
    </div>
  );
}

export function ItemSheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useItem(id);
  return (
    <Sheet open={Boolean(id)} onOpenChange={(o) => !o && onClose()} title={q.data?.title ?? "Item"}>
      {q.data ? (
        <Detail key={q.data.id} item={q.data} onClose={onClose} />
      ) : q.isError ? (
        <p className="p-8 text-sm text-brick">This item couldn’t be loaded.</p>
      ) : (
        <div className="space-y-3 p-8">
          <div className="h-8 w-2/3 animate-pulse rounded bg-paper-2" />
          <div className="h-4 w-1/3 animate-pulse rounded bg-paper-2" />
        </div>
      )}
    </Sheet>
  );
}
