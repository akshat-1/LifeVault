import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api, request } from "../api/client";
import { keys, syncNow, useSyncConfig, useVaultStatus } from "../api/hooks";
import type { ProviderId } from "../api/types";
import { IconCloud, IconDownload, IconKey, IconLock, IconPower } from "../components/Icons";
import { Confirm, Field, Modal, useUi } from "../components/ui";
import { formatBytes } from "../lib/money";
import { agoLabel } from "../lib/time";
import { copyText, cx, downloadBlob } from "../lib/util";

const PROVIDERS: { id: ProviderId; label: string; blurb: string }[] = [
  { id: "local_folder", label: "Folder", blurb: "Any synced folder: Syncthing, Dropbox, a NAS or a USB drive." },
  { id: "s3", label: "S3-compatible", blurb: "AWS S3, MinIO, Cloudflare R2, Backblaze B2." },
  { id: "gdrive", label: "Google Drive", blurb: "Hidden app folder, with your own OAuth client." },
  { id: "onedrive", label: "OneDrive", blurb: "App folder, with your own OAuth client." },
];

function SyncSetup({ onDone }: { onDone: () => void }) {
  const [pid, setPid] = useState<ProviderId>("local_folder");
  const [cfg, setCfg] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const qc = useQueryClient();
  const { toast } = useUi();
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) => setCfg((c) => ({ ...c, [k]: e.target.value }));

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      if (pid === "gdrive" || pid === "onedrive") {
        const res = await api.post<{ auth_url: string }>("/api/sync/oauth/start", { provider_id: pid, client_id: cfg.client_id, client_secret: cfg.client_secret || undefined });
        window.open(res.auth_url, "_blank", "noopener");
        toast({ message: "Finish signing in in the new tab, then come back." });
      } else {
        const body =
          pid === "local_folder"
            ? { provider_id: pid, config: { path: cfg.path } }
            : {
                provider_id: pid,
                config: { bucket: cfg.bucket, prefix: cfg.prefix, region: cfg.region, endpoint_url: cfg.endpoint_url },
                secrets: { access_key_id: cfg.access_key_id ?? "", secret_access_key: cfg.secret_access_key ?? "" },
              };
        await api.put("/api/sync/config", body);
        toast({ message: "Sync connected" });
      }
      void qc.invalidateQueries({ queryKey: keys.sync });
      void qc.invalidateQueries({ queryKey: keys.status });
      onDone();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not connect");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2">
        {PROVIDERS.map((p) => (
          <button key={p.id} onClick={() => setPid(p.id)} className={cx("rounded-xl border p-3 text-left transition", pid === p.id ? "border-ink bg-paper-2" : "border-rule hover:border-ink-faint")} aria-pressed={pid === p.id}>
            <span className="block text-sm font-semibold">{p.label}</span>
            <span className="block text-xs text-ink-faint">{p.blurb}</span>
          </button>
        ))}
      </div>
      {pid === "local_folder" && <Field label="Folder path" hint="Must already exist. Only vault.pvault (encrypted) is written there."><input className="field font-mono text-sm" onChange={set("path")} placeholder="/home/me/Sync/LifeVault" /></Field>}
      {pid === "s3" && (
        <div className="grid grid-cols-2 gap-3">
          <Field label="Bucket"><input className="field" onChange={set("bucket")} /></Field>
          <Field label="Prefix"><input className="field" onChange={set("prefix")} placeholder="lifevault/" /></Field>
          <Field label="Region"><input className="field" onChange={set("region")} placeholder="us-east-1" /></Field>
          <Field label="Endpoint URL"><input className="field" onChange={set("endpoint_url")} placeholder="optional" /></Field>
          <Field label="Access key ID"><input className="field font-mono text-xs" onChange={set("access_key_id")} autoComplete="off" /></Field>
          <Field label="Secret access key"><input type="password" className="field font-mono text-xs" onChange={set("secret_access_key")} autoComplete="off" /></Field>
          <p className="col-span-2 text-xs text-ink-faint">Credentials go to your OS keychain, never into the vault or onto disk.</p>
        </div>
      )}
      {(pid === "gdrive" || pid === "onedrive") && (
        <div className="space-y-3">
          <Field label="OAuth client ID"><input className="field font-mono text-xs" onChange={set("client_id")} /></Field>
          {pid === "gdrive" && <Field label="Client secret (installed-app clients)"><input className="field font-mono text-xs" onChange={set("client_secret")} /></Field>}
          <p className="text-xs text-ink-faint">Redirect URI: <code className="font-mono">{location.origin}/api/sync/oauth/callback</code></p>
        </div>
      )}
      {error && <p className="text-sm text-brick" role="alert">{error}</p>}
      <div className="flex justify-end">
        <button className="btn btn-ink" onClick={() => void submit()} disabled={busy}>{busy ? "Connecting…" : pid === "gdrive" || pid === "onedrive" ? "Sign in" : "Connect"}</button>
      </div>
    </div>
  );
}

export function VaultPanel({ onLock, onQuit }: { onLock: () => void; onQuit: () => void }) {
  const status = useVaultStatus();
  const sync = useSyncConfig();
  const { toast } = useUi();
  const qc = useQueryClient();
  const [setup, setSetup] = useState(false);
  const [rotate, setRotate] = useState(false);
  const [rekey, setRekey] = useState(true);
  const [rotatePass, setRotatePass] = useState("");
  const [newKey, setNewKey] = useState<string | null>(null);
  const [pass, setPass] = useState("");
  const [busy, setBusy] = useState(false);
  const s = status.data;

  const doExport = async () => {
    const res = await request<Response>("/api/vault/export", { raw: true });
    downloadBlob(await res.blob(), "vault.pvault");
    toast({ message: "Exported vault.pvault (still encrypted)" });
  };

  const doRotate = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ master_key: string }>("/api/vault/rotate-master-key", { rekey_dek: rekey, passphrase: rotatePass || undefined });
      setNewKey(res.master_key);
      setRotatePass("");
      void qc.invalidateQueries({ queryKey: keys.status });
    } catch (e) {
      toast({ message: e instanceof ApiError ? e.message : "Rotation failed", tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const savePass = async (value: string | null) => {
    try {
      await api.put("/api/vault/passphrase", { passphrase: value });
      setPass("");
      void qc.invalidateQueries({ queryKey: keys.status });
      toast({ message: value ? "Passphrase set" : "Passphrase removed" });
    } catch (e) {
      toast({ message: e instanceof ApiError ? e.message : "Could not update passphrase", tone: "error" });
    }
  };

  return (
    <div>
      <div className="mb-6">
        <p className="eyebrow">Vault</p>
        <h1 className="display text-4xl">Keys, storage and sync</h1>
      </div>
      <div className="grid gap-5 lg:grid-cols-2">
        <section className="card p-5">
          <div className="mb-3 flex items-center gap-2"><IconCloud className="text-indigo" /><h2 className="display text-xl">Sync</h2></div>
          {sync.data?.provider_id ? (
            <div className="space-y-3 text-sm">
              <p>
                Connected to <b>{PROVIDERS.find((p) => p.id === sync.data!.provider_id)?.label}</b>
                {sync.data.config.path && <> at <code className="font-mono text-xs">{sync.data.config.path}</code></>}
                {sync.data.config.bucket && <> · bucket <code className="font-mono text-xs">{sync.data.config.bucket}</code></>}
              </p>
              <p className="text-ink-soft">
                Status: <b>{sync.data.status.replace("_", " ")}</b> · last synced {sync.data.last_synced_at ? agoLabel(sync.data.last_synced_at) : "never"} · revision {sync.data.rev}
              </p>
              {sync.data.error && <p className="rounded-lg bg-brick-wash px-3 py-2 text-xs text-brick">{sync.data.error}</p>}
              <div className="flex gap-2">
                <button className="btn btn-ink" onClick={async () => {
                  const r = await syncNow().catch((e: unknown) => ({ status: "error", message: e instanceof ApiError ? e.message : "failed" }));
                  toast({ message: r.status === "synced" ? "Synced" : `Sync: ${r.status}${"message" in r && r.message ? ` (${r.message})` : ""}` });
                  void qc.invalidateQueries();
                }}>Sync now</button>
                <button className="btn btn-line" onClick={() => setSetup(true)}>Change</button>
              </div>
            </div>
          ) : (
            <div className="space-y-3 text-sm text-ink-soft">
              <p>Sync is off. Bring your own storage: LifeVault uploads a single encrypted file, and only your devices hold the key.</p>
              <button className="btn btn-ink" onClick={() => setSetup(true)}>Set up sync</button>
            </div>
          )}
        </section>

        <section className="card p-5">
          <div className="mb-3 flex items-center gap-2"><IconKey className="text-saffron" /><h2 className="display text-xl">Keys</h2></div>
          <div className="space-y-4 text-sm">
            <div className="flex items-center justify-between gap-3">
              <p className="text-ink-soft">Rotate the Master Key if it may have leaked.</p>
              <button className="btn btn-line shrink-0" onClick={() => { setNewKey(null); setRotate(true); }}>Rotate</button>
            </div>
            <div className="border-t hairline pt-4">
              <p className="mb-2 text-ink-soft">
                Passphrase on this vault: <b className="text-ink">{s?.has_passphrase_slot ? "on" : "off"}</b>
              </p>
              <div className="flex gap-2">
                <input type="password" className="field" placeholder={s?.has_passphrase_slot ? "New passphrase" : "Set a passphrase"} value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="new-password" aria-label="New passphrase" />
                <button className="btn btn-ink shrink-0" disabled={pass.length < 8} onClick={() => void savePass(pass)}>Save</button>
              </div>
              {s?.has_passphrase_slot && <button className="mt-2 text-xs text-brick hover:underline" onClick={() => void savePass(null)}>Remove passphrase</button>}
            </div>
          </div>
        </section>

        <section className="card p-5">
          <div className="mb-3 flex items-center gap-2"><IconDownload className="text-sage" /><h2 className="display text-xl">Backup</h2></div>
          <p className="mb-3 text-sm text-ink-soft">
            Download the encrypted vault. With the Master Key it opens on any device, through “Import”.
          </p>
          <div className="flex items-center justify-between">
            <span className="text-xs text-ink-faint">
              {s?.size_bytes ? `Database ${formatBytes(s.size_bytes)}` : ""}
              {s?.size_warning && <span className="ml-2 text-saffron">Getting large: prune old attachments</span>}
            </span>
            <button className="btn btn-line" onClick={() => void doExport()} data-testid="export-vault">Export .pvault</button>
          </div>
        </section>

        <section className="card p-5">
          <div className="mb-3 flex items-center gap-2"><IconLock className="text-ink-soft" /><h2 className="display text-xl">Session</h2></div>
          <p className="mb-3 text-sm text-ink-soft">
            Locks automatically after {s?.idle_lock_minutes ?? 15} minutes idle. Locking writes the encrypted mirror and wipes the key from memory. Quit also stops the background service, after a final save and sync.
          </p>
          <div className="flex flex-wrap gap-2">
            <button className="btn btn-ink" onClick={onLock}><IconLock size={16} /> Lock now</button>
            <button className="btn btn-line" onClick={onQuit}><IconPower size={16} /> Quit LifeVault</button>
          </div>
        </section>
      </div>

      <Modal open={setup} onOpenChange={setSetup} title="Connect storage" description="Only one encrypted file, vault.pvault, is ever written." wide>
        <SyncSetup onDone={() => setSetup(false)} />
      </Modal>

      {newKey ? (
        <Modal open={rotate} onOpenChange={setRotate} title="Your new Master Key">
          <p className="mb-3 text-sm text-ink-soft">The old key no longer opens this vault. Save the new one now; it won’t be shown again.</p>
          <code className="block rounded-xl bg-paper-2 p-4 font-mono text-sm tracking-wider break-words select-all">{newKey}</code>
          <div className="mt-4 flex justify-end gap-2">
            <button className="btn btn-line" onClick={async () => toast({ message: (await copyText(newKey)) ? "Copied" : "Copy failed" })}>Copy</button>
            <button className="btn btn-ink" onClick={() => setRotate(false)}>Done</button>
          </div>
        </Modal>
      ) : (
        <Confirm
          open={rotate}
          onOpenChange={setRotate}
          title="Rotate the Master Key?"
          confirmLabel="Rotate"
          busy={busy}
          onConfirm={() => void doRotate()}
          body={
            <div className="space-y-3">
              <p>A new key is generated and the current one stops working on this vault.</p>
              <label className="flex items-start gap-2">
                <input type="checkbox" checked={rekey} onChange={(e) => setRekey(e.target.checked)} className="mt-1" />
                <span>Also re-encrypt with a fresh data key (recommended). Old copies of the file stay readable with the old key, but nothing new is.</span>
              </label>
              {rekey && s?.has_passphrase_slot && (
                <input type="password" className="field" placeholder="Passphrase (to keep it working)" value={rotatePass} onChange={(e) => setRotatePass(e.target.value)} />
              )}
            </div>
          }
        />
      )}
    </div>
  );
}
