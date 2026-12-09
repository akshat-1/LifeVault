import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { QuitResult, SaveState } from "../api/types";
import { agoLabel } from "../lib/time";
import { cx } from "../lib/util";
import { IconCheck, IconPower, IconX } from "./Icons";
import { Modal } from "./ui";

const PROVIDER_NAME: Record<string, string> = {
  local_folder: "your sync folder",
  s3: "S3",
  gdrive: "Google Drive",
  onedrive: "OneDrive",
};

type Phase = { kind: "idle" } | { kind: "working" } | { kind: "sync-failed"; reason: string } | { kind: "save-failed"; reason: string };

function Check({ ok, pending, children }: { ok: boolean | null; pending?: boolean; children: React.ReactNode }) {
  return (
    <li className="flex items-start gap-3">
      <span
        className={cx(
          "mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full",
          pending ? "bg-indigo-wash text-indigo" : ok === null ? "bg-paper-2 text-ink-faint" : ok ? "bg-sage-wash text-sage" : "bg-saffron-wash text-saffron",
        )}
      >
        {pending ? (
          <span className="h-2 w-2 animate-pulse rounded-full bg-indigo" />
        ) : ok === false ? (
          <span className="text-[11px] font-bold">!</span>
        ) : ok === null ? (
          <span className="h-0.5 w-2 rounded bg-ink-faint" />
        ) : (
          <IconCheck size={12} />
        )}
      </span>
      <span className="text-sm">{children}</span>
    </li>
  );
}

/** Quit only once everything is on disk (and uploaded, unless the user knowingly skips it). */
export function QuitDialog({ open, onOpenChange, onStopped }: { open: boolean; onOpenChange: (o: boolean) => void; onStopped: (r: QuitResult) => void }) {
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const state = useQuery({
    queryKey: ["save-state"],
    queryFn: ({ signal }) => api.get<SaveState>("/api/system/save-state", signal),
    enabled: open,
    refetchInterval: open && phase.kind === "idle" ? 1500 : false,
    gcTime: 0,
  });
  const s = state.data;
  const where = s?.sync.provider_id ? (PROVIDER_NAME[s.sync.provider_id] ?? s.sync.provider_id) : "";
  const working = phase.kind === "working";

  const quit = async (force: boolean) => {
    setPhase({ kind: "working" });
    try {
      onStopped(await api.post<QuitResult>("/api/system/quit", { force }));
    } catch (e) {
      const body = e instanceof ApiError ? (e.body as { error?: string; reason?: string; detail?: string } | null) : null;
      if (body?.error === "SyncPending") setPhase({ kind: "sync-failed", reason: body.reason ?? "unknown error" });
      else setPhase({ kind: "save-failed", reason: body?.detail ?? (e instanceof Error ? e.message : "LifeVault could not stop") });
    }
  };

  const close = (o: boolean) => {
    if (working) return;
    onOpenChange(o);
    if (!o) setPhase({ kind: "idle" });
  };

  return (
    <Modal open={open} onOpenChange={close} title="Quit LifeVault?" description="The background service stops after a final save. Your data stays encrypted on disk.">
      <ul className="space-y-3" data-testid="quit-checks">
        {!s ? (
          <Check ok={null} pending>Checking…</Check>
        ) : s.locked ? (
          <Check ok>Vault is locked; everything is already saved on this device.</Check>
        ) : (
          <>
            <Check ok={!s.unsaved_local_changes || working} pending={working && s.unsaved_local_changes}>
              {s.unsaved_local_changes ? "Recent changes will be saved to this device now." : "All changes are saved on this device."}
            </Check>
            {s.sync.configured ? (
              <Check ok={phase.kind === "sync-failed" ? false : !s.sync.pending_changes} pending={working && s.sync.pending_changes}>
                {s.sync.pending_changes
                  ? `Changes waiting to upload to ${where}. They’ll upload now.`
                  : `Up to date with ${where}${s.sync.last_synced_at ? ` (synced ${agoLabel(s.sync.last_synced_at)})` : ""}.`}
              </Check>
            ) : (
              <Check ok={null}>Sync isn’t set up; this device holds the only copy.</Check>
            )}
            <Check ok>The key is wiped from memory when the service stops.</Check>
          </>
        )}
      </ul>

      {phase.kind === "sync-failed" && (
        <div className="mt-4 rounded-xl bg-saffron-wash px-4 py-3 text-sm" role="alert">
          <p className="font-semibold">Saved on this device, but not uploaded.</p>
          <p className="mt-1 text-ink-soft">{phase.reason}. Nothing is lost: the changes upload the next time LifeVault runs and can reach {where}.</p>
        </div>
      )}
      {phase.kind === "save-failed" && (
        <div className="mt-4 flex gap-2 rounded-xl bg-brick-wash px-4 py-3 text-sm text-brick" role="alert">
          <IconX size={16} className="mt-0.5 shrink-0" />
          <p>
            <b>Not quitting.</b> {phase.reason}
          </p>
        </div>
      )}

      <div className="mt-6 flex justify-end gap-2">
        <button className="btn btn-ghost" onClick={() => close(false)} disabled={working}>Keep running</button>
        {phase.kind === "sync-failed" ? (
          <button className="btn btn-danger" onClick={() => void quit(true)} data-testid="quit-anyway">Quit without uploading</button>
        ) : (
          <button className="btn btn-ink" onClick={() => void quit(false)} disabled={working || !s} data-testid="confirm-quit">
            <IconPower size={16} /> {working ? (s?.sync.configured ? "Saving and syncing…" : "Saving…") : phase.kind === "save-failed" ? "Try again" : "Save and quit"}
          </button>
        )}
      </div>
    </Modal>
  );
}

export function StoppedScreen({ result }: { result: QuitResult }) {
  return (
    <div className="grid min-h-dvh place-items-center px-6 text-center">
      <div className="max-w-md" data-testid="stopped">
        <span className="mx-auto mb-5 grid h-12 w-12 place-items-center rounded-2xl bg-ink text-saffron">
          <IconPower size={22} />
        </span>
        <h1 className="display text-4xl">LifeVault has stopped</h1>
        <p className="mt-3 text-ink-soft">
          Everything was saved{result.synced ? " and synced" : ""}, and the key was wiped from memory.
          {result.synced === false && " Pending changes will upload next time."} You can close this tab.
        </p>
        <p className="mt-6 text-sm text-ink-faint">
          Start it again with <code className="rounded bg-paper-2 px-1.5 py-0.5 font-mono text-xs">./lifevault start</code>
        </p>
      </div>
    </div>
  );
}
