import { useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { api, onVaultLocked } from "./api/client";
import { keys, syncNow, useVaultStatus } from "./api/hooks";
import type { QuitResult, VaultStatus } from "./api/types";
import { IconArchive, IconLock, IconMoon, IconPlus, IconPower, IconPulse, IconSearch, IconStream, IconSun, IconVault } from "./components/Icons";
import { ItemSheet } from "./components/ItemSheet";
import { OmniBar } from "./components/OmniBar";
import { QuitDialog, StoppedScreen } from "./components/QuitDialog";
import { UiProvider } from "./components/ui";
import { agoLabel } from "./lib/time";
import { cx, isMac } from "./lib/util";
import { DoneVault } from "./screens/DoneVault";
import { Gate } from "./screens/Gate";
import { Pulse } from "./screens/Pulse";
import { Stream } from "./screens/Stream";
import { VaultPanel } from "./screens/VaultPanel";

type Tab = "pulse" | "stream" | "done" | "vault";
const TABS: { id: Tab; label: string; Icon: typeof IconPulse }[] = [
  { id: "pulse", label: "Pulse", Icon: IconPulse },
  { id: "stream", label: "Stream", Icon: IconStream },
  { id: "done", label: "Done Vault", Icon: IconArchive },
  { id: "vault", label: "Vault", Icon: IconVault },
];

const SYNC_LABEL: Record<string, { text: string; tone: string }> = {
  synced: { text: "Synced", tone: "bg-sage" },
  dirty: { text: "Changes pending", tone: "bg-saffron" },
  syncing: { text: "Syncing", tone: "bg-indigo animate-pulse" },
  encrypting: { text: "Encrypting", tone: "bg-indigo animate-pulse" },
  offline_queued: { text: "Offline, queued", tone: "bg-saffron" },
  conflict_warning: { text: "Retrying sync", tone: "bg-saffron" },
  error: { text: "Sync error", tone: "bg-brick" },
  not_configured: { text: "Local only", tone: "bg-ink-faint" },
  locked: { text: "Locked", tone: "bg-ink-faint" },
};

function SyncPill({ status }: { status: VaultStatus }) {
  const s = status.sync;
  const label = SYNC_LABEL[s.status] ?? { text: s.status, tone: "bg-ink-faint" };
  const title = s.error ?? (s.last_synced_at ? `Last synced ${agoLabel(s.last_synced_at)}` : "");
  return (
    <button
      className="pill border border-rule bg-card text-ink-soft hover:text-ink"
      title={title}
      onClick={() => s.provider_id && void syncNow().catch(() => undefined)}
      data-testid="sync-pill"
    >
      <span className={cx("h-2 w-2 rounded-full", label.tone)} />
      {label.text}
    </button>
  );
}

function useTheme() {
  const prefersDark = typeof matchMedia !== "undefined" && matchMedia("(prefers-color-scheme: dark)").matches;
  const [dark, setDark] = useState(prefersDark);
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);
  return [dark, () => setDark((d) => !d)] as const;
}

function Shell({ status, onLock, onQuit }: { status: VaultStatus; onLock: () => void; onQuit: () => void }) {
  const [tab, setTab] = useState<Tab>("pulse");
  const [captureOpen, setCaptureOpen] = useState(false);
  const [seed, setSeed] = useState<string | undefined>();
  const [captureKey, setCaptureKey] = useState(0);
  const [itemId, setItemId] = useState<string | null>(null);
  const [dark, toggleTheme] = useTheme();

  const openCapture = useCallback((s?: string) => {
    setSeed(s);
    setCaptureKey((k) => k + 1);
    setCaptureOpen(true);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openCapture();
      } else if ((e.metaKey || e.ctrlKey) && e.key === "/") {
        e.preventDefault();
        openCapture("/");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openCapture]);

  return (
    <UiProvider openItem={setItemId} openCapture={openCapture}>
      <div className="mx-auto flex min-h-dvh max-w-[1400px]">
        <nav className="sticky top-0 hidden h-dvh w-60 shrink-0 flex-col gap-1 px-4 py-6 md:flex" aria-label="Main">
          <div className="mb-6 flex items-center gap-2.5 px-2">
            <span className="grid h-9 w-9 place-items-center rounded-xl bg-ink text-saffron"><IconVault size={18} /></span>
            <span className="display text-xl">LifeVault</span>
          </div>
          <button className="btn btn-ink mb-4 justify-between !rounded-xl" onClick={() => openCapture()} data-testid="open-capture">
            <span className="flex items-center gap-2"><IconPlus size={16} /> Capture</span>
            <kbd className="text-[11px] opacity-60">{isMac ? "⌘" : "Ctrl"} K</kbd>
          </button>
          {TABS.map(({ id, label, Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              aria-current={tab === id ? "page" : undefined}
              className={cx("relative flex items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm font-medium transition", tab === id ? "text-ink" : "text-ink-soft hover:bg-paper-2/70 hover:text-ink")}
            >
              {tab === id && <motion.span layoutId="nav-active" className="absolute inset-0 rounded-xl bg-card shadow-[var(--shadow-card)]" transition={{ type: "spring", stiffness: 400, damping: 34 }} />}
              <Icon size={18} className="relative" />
              <span className="relative">{label}</span>
            </button>
          ))}
          <div className="mt-auto space-y-3 px-1">
            <SyncPill status={status} />
            <div className="flex gap-1">
              <button className="btn btn-ghost !p-2" onClick={() => openCapture("/")} aria-label="Search"><IconSearch size={18} /></button>
              <button className="btn btn-ghost !p-2" onClick={toggleTheme} aria-label="Toggle theme">{dark ? <IconSun size={18} /> : <IconMoon size={18} />}</button>
              <button className="btn btn-ghost !p-2" onClick={onLock} aria-label="Lock vault" data-testid="lock"><IconLock size={18} /></button>
              <button className="btn btn-ghost !p-2 hover:!text-brick" onClick={onQuit} aria-label="Quit LifeVault" title="Quit LifeVault" data-testid="quit"><IconPower size={18} /></button>
            </div>
          </div>
        </nav>

        <main className="min-w-0 flex-1 px-4 pt-6 pb-28 sm:px-8 md:pt-10 md:pb-16">
          <div className="mb-6 flex items-center justify-between md:hidden">
            <span className="display text-xl">LifeVault</span>
            <div className="flex items-center gap-1">
              <SyncPill status={status} />
              <button className="btn btn-ghost !p-2" onClick={toggleTheme} aria-label="Toggle theme">{dark ? <IconSun size={18} /> : <IconMoon size={18} />}</button>
              <button className="btn btn-ghost !p-2" onClick={onLock} aria-label="Lock vault"><IconLock size={18} /></button>
              <button className="btn btn-ghost !p-2" onClick={onQuit} aria-label="Quit LifeVault"><IconPower size={18} /></button>
            </div>
          </div>
          <AnimatePresence mode="wait">
            <motion.div key={tab} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -4 }} transition={{ duration: 0.16 }}>
              {tab === "pulse" && <Pulse />}
              {tab === "stream" && <Stream />}
              {tab === "done" && <DoneVault />}
              {tab === "vault" && <VaultPanel onLock={onLock} onQuit={onQuit} />}
            </motion.div>
          </AnimatePresence>
        </main>
      </div>

      {/* mobile: bottom tabs + floating capture */}
      <nav className="fixed inset-x-0 bottom-0 z-30 flex border-t hairline bg-card/95 pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden" aria-label="Main">
        {TABS.map(({ id, label, Icon }) => (
          <button key={id} onClick={() => setTab(id)} className={cx("flex flex-1 flex-col items-center gap-0.5 py-2.5 text-[11px]", tab === id ? "text-ink" : "text-ink-faint")} aria-current={tab === id ? "page" : undefined}>
            <Icon size={20} />
            {label}
          </button>
        ))}
      </nav>
      <button className="btn btn-ink fixed right-5 bottom-20 z-30 !h-14 !w-14 !p-0 shadow-[var(--shadow-lift)] md:hidden" onClick={() => openCapture()} aria-label="Capture">
        <IconPlus size={24} />
      </button>

      <OmniBar key={captureKey} open={captureOpen} onOpenChange={setCaptureOpen} seed={seed} />
      <ItemSheet id={itemId} onClose={() => setItemId(null)} />
    </UiProvider>
  );
}

export default function App() {
  const qc = useQueryClient();
  const [stopped, setStopped] = useState<QuitResult | null>(null);
  const [quitOpen, setQuitOpen] = useState(false);
  const status = useVaultStatus(!stopped);

  /** Drop every cached decrypted value, keeping only the (non-secret) vault status. */
  const forget = useCallback(() => {
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== keys.status[0] });
    void qc.invalidateQueries({ queryKey: keys.status });
  }, [qc]);

  useEffect(() => onVaultLocked(forget), [forget]);

  const lock = useCallback(async () => {
    await api.post("/api/vault/lock").catch(() => undefined);
    forget();
  }, [forget]);

  const quitDialog = (
    <QuitDialog
      open={quitOpen}
      onOpenChange={setQuitOpen}
      onStopped={(r) => {
        qc.clear();
        setQuitOpen(false);
        setStopped(r);
      }}
    />
  );

  if (stopped) return <StoppedScreen result={stopped} />;
  if (status.isError) {
    return (
      <div className="grid min-h-dvh place-items-center p-6 text-center">
        <div>
          <h1 className="display text-3xl">Can’t reach the LifeVault service</h1>
          <p className="mt-2 text-ink-soft">Start it with <code className="font-mono text-sm">python -m app</code>, then reload.</p>
        </div>
      </div>
    );
  }
  if (!status.data) return <div className="min-h-dvh" />;
  return (
    <>
      {status.data.locked ? (
        <Gate status={status.data} onUnlocked={() => { qc.clear(); void status.refetch(); }} onQuit={() => setQuitOpen(true)} />
      ) : (
        <Shell status={status.data} onLock={() => void lock()} onQuit={() => setQuitOpen(true)} />
      )}
      {quitDialog}
    </>
  );
}
