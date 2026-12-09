import * as Dialog from "@radix-ui/react-dialog";
import { AnimatePresence, motion } from "motion/react";
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { cx } from "../lib/util";
import { IconX } from "./Icons";

/* ---------------- app-wide UI actions ---------------- */
interface Toast {
  id: number;
  message: string;
  tone?: "ok" | "warn" | "error";
  action?: { label: string; run: () => void };
}
interface UiApi {
  openItem: (id: string) => void;
  openCapture: (seed?: string) => void;
  toast: (t: Omit<Toast, "id">) => void;
}
const UiCtx = createContext<UiApi | null>(null);
export const useUi = () => {
  const v = useContext(UiCtx);
  if (!v) throw new Error("UiProvider missing");
  return v;
};

export function UiProvider({ children, openItem, openCapture }: { children: ReactNode; openItem: (id: string) => void; openCapture: (seed?: string) => void }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);
  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const toast = useCallback(
    (t: Omit<Toast, "id">) => {
      const id = nextId.current++;
      setToasts((all) => [...all.slice(-2), { ...t, id }]);
      setTimeout(() => dismiss(id), t.action ? 8000 : 4000);
    },
    [dismiss],
  );
  const api = useMemo(() => ({ openItem, openCapture, toast }), [openItem, openCapture, toast]);
  return (
    <UiCtx.Provider value={api}>
      {children}
      <div className="pointer-events-none fixed inset-x-0 bottom-24 z-[60] flex flex-col items-center gap-2 px-4 md:bottom-6" aria-live="polite">
        <AnimatePresence>
          {toasts.map((t) => (
            <motion.div
              key={t.id}
              initial={{ opacity: 0, y: 16, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, transition: { duration: 0.15 } }}
              transition={{ type: "spring", stiffness: 420, damping: 32 }}
              className={cx(
                "pointer-events-auto flex items-center gap-3 rounded-full py-2 pr-2 pl-4 text-sm shadow-[var(--shadow-lift)]",
                t.tone === "error" ? "bg-brick text-card" : "bg-ink text-paper",
              )}
              role="status"
            >
              <span>{t.message}</span>
              {t.action && (
                <button
                  className="rounded-full bg-paper/15 px-3 py-1 font-semibold hover:bg-paper/25"
                  onClick={() => {
                    t.action!.run();
                    dismiss(t.id);
                  }}
                >
                  {t.action.label}
                </button>
              )}
              <button aria-label="Dismiss" className="rounded-full p-1 opacity-60 hover:opacity-100" onClick={() => dismiss(t.id)}>
                <IconX size={14} />
              </button>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </UiCtx.Provider>
  );
}

/* ---------------- dialogs ---------------- */
export function Modal({
  open,
  onOpenChange,
  title,
  description,
  children,
  wide = false,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: string;
  description?: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open && (
          <Dialog.Portal forceMount>
            <Dialog.Overlay asChild forceMount>
              <motion.div className="fixed inset-0 z-50 bg-ink/30 backdrop-blur-[2px]" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} />
            </Dialog.Overlay>
            <Dialog.Content asChild forceMount aria-describedby={description ? undefined : undefined}>
              <motion.div
                className={cx("card fixed top-[12vh] left-1/2 z-50 w-[calc(100vw-2rem)] -translate-x-1/2 p-6", wide ? "max-w-2xl" : "max-w-md")}
                initial={{ opacity: 0, y: 12, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: 6, scale: 0.99, transition: { duration: 0.12 } }}
                transition={{ type: "spring", stiffness: 380, damping: 30 }}
              >
                <Dialog.Title className="display text-2xl">{title}</Dialog.Title>
                {description ? (
                  <Dialog.Description className="mt-1 text-sm text-ink-soft">{description}</Dialog.Description>
                ) : (
                  <Dialog.Description className="sr-only">{title}</Dialog.Description>
                )}
                <div className="mt-5">{children}</div>
                <Dialog.Close className="btn btn-ghost absolute top-3 right-3 !p-2" aria-label="Close">
                  <IconX size={16} />
                </Dialog.Close>
              </motion.div>
            </Dialog.Content>
          </Dialog.Portal>
        )}
      </AnimatePresence>
    </Dialog.Root>
  );
}

/** Right-hand sheet on desktop, bottom sheet on mobile. */
export function Sheet({ open, onOpenChange, title, children }: { open: boolean; onOpenChange: (o: boolean) => void; title: string; children: ReactNode }) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open && (
          <Dialog.Portal forceMount>
            <Dialog.Overlay asChild forceMount>
              <motion.div className="fixed inset-0 z-40 bg-ink/25" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} />
            </Dialog.Overlay>
            <Dialog.Content asChild forceMount>
              <motion.aside
                className="fixed inset-x-0 bottom-0 z-40 max-h-[92dvh] overflow-y-auto rounded-t-[22px] border-t border-rule bg-card shadow-[var(--shadow-lift)] scroll-quiet md:inset-y-0 md:right-0 md:left-auto md:max-h-none md:w-[min(560px,92vw)] md:rounded-none md:rounded-l-[22px] md:border-t-0 md:border-l"
                initial={{ opacity: 0, x: 0, y: 40 }}
                animate={{ opacity: 1, x: 0, y: 0 }}
                exit={{ opacity: 0, y: 30, transition: { duration: 0.16 } }}
                transition={{ type: "spring", stiffness: 340, damping: 34 }}
              >
                <Dialog.Title className="sr-only">{title}</Dialog.Title>
                <Dialog.Description className="sr-only">{title}</Dialog.Description>
                {children}
              </motion.aside>
            </Dialog.Content>
          </Dialog.Portal>
        )}
      </AnimatePresence>
    </Dialog.Root>
  );
}

export function Confirm({
  open,
  onOpenChange,
  title,
  body,
  confirmLabel,
  danger,
  onConfirm,
  busy,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: string;
  body: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  onConfirm: () => void;
  busy?: boolean;
}) {
  return (
    <Modal open={open} onOpenChange={onOpenChange} title={title}>
      <div className="text-sm text-ink-soft">{body}</div>
      <div className="mt-6 flex justify-end gap-2">
        <button className="btn btn-ghost" onClick={() => onOpenChange(false)}>Cancel</button>
        <button className={cx("btn", danger ? "btn-danger" : "btn-ink")} onClick={onConfirm} disabled={busy}>
          {confirmLabel}
        </button>
      </div>
    </Modal>
  );
}

export function Empty({ title, hint }: { title: string; hint?: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-rule px-4 py-6 text-center">
      <p className="display-quiet text-ink-soft italic">{title}</p>
      {hint && <p className="mt-1 text-xs text-ink-faint">{hint}</p>}
    </div>
  );
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <label className="block">
      <span className="eyebrow mb-1.5 block">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-ink-faint">{hint}</span>}
    </label>
  );
}
