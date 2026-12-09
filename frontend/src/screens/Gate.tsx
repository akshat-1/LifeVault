import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import { ApiError, request } from "../api/client";
import type { VaultStatus } from "../api/types";
import { IconCopy, IconDownload, IconKey, IconLock, IconVault } from "../components/Icons";
import { checkMasterKey, type KeyCheck } from "../lib/masterkey";
import { copyText, cx, downloadBlob } from "../lib/util";

type Mode = "unlock" | "create" | "import";

function useKeyCheck(value: string): KeyCheck {
  const [check, setCheck] = useState<KeyCheck>({ state: "empty" });
  useEffect(() => {
    let live = true;
    void checkMasterKey(value).then((c) => live && setCheck(c));
    return () => {
      live = false;
    };
  }, [value]);
  return check;
}

function KeyInput({ value, onChange, autoFocus }: { value: string; onChange: (v: string) => void; autoFocus?: boolean }) {
  const check = useKeyCheck(value);
  return (
    <div>
      <textarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        rows={2}
        autoFocus={autoFocus}
        spellCheck={false}
        autoComplete="off"
        aria-label="Master Key"
        placeholder="LVK1-XXXX-XXXX-…"
        className={cx(
          "field resize-none font-mono text-sm tracking-wide uppercase",
          check.state === "invalid" && "!border-brick",
          check.state === "valid" && "!border-sage",
        )}
      />
      <p className={cx("mt-1.5 min-h-5 text-xs", check.state === "invalid" ? "text-brick" : check.state === "valid" ? "text-sage" : "text-ink-faint")} aria-live="polite">
        {check.state === "invalid" && check.reason}
        {check.state === "valid" && "✓ Checksum OK"}
        {check.state === "incomplete" && `${check.have} of 55 characters`}
        {check.state === "empty" && "Spaces and dashes are optional."}
      </p>
    </div>
  );
}

function RevealKey({ masterKey, onDone }: { masterKey: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  const [confirm, setConfirm] = useState("");
  const lastBlock = masterKey.split("-").at(-1) ?? "";
  const ok = confirm.trim().toUpperCase() === lastBlock;
  return (
    <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} className="space-y-5">
      <div>
        <p className="eyebrow">Your Master Key</p>
        <h2 className="display mt-1 text-3xl">Write this down. It’s the only way back in.</h2>
        <p className="mt-2 text-sm text-ink-soft">
          LifeVault can’t recover it. Anyone holding it, plus a copy of your vault file, can read everything. Keep it offline: on paper or in a password manager.
        </p>
      </div>
      <div className="perforated rounded-xl border border-rule bg-paper-2 py-5 pr-5 pl-7">
        <code className="block font-mono text-[15px] leading-7 font-medium tracking-[0.08em] break-words select-all" data-testid="master-key">
          {masterKey}
        </code>
        <div className="mt-4 flex flex-wrap gap-2">
          <button
            className="btn btn-line !py-1.5 text-xs"
            onClick={async () => {
              setCopied(await copyText(masterKey));
            }}
          >
            <IconCopy size={14} /> {copied ? "Copied" : "Copy"}
          </button>
          <button
            className="btn btn-line !py-1.5 text-xs"
            onClick={() => downloadBlob(new Blob([`LifeVault Master Key\n\n${masterKey}\n\nKeep this file somewhere safe and offline.\n`], { type: "text/plain" }), "lifevault-master-key.lvkey.txt")}
          >
            <IconDownload size={14} /> Save as .txt
          </button>
        </div>
      </div>
      <label className="block">
        <span className="text-sm">
          To confirm you saved it, type the <b>last block</b> ({lastBlock.length} characters):
        </span>
        <input
          className="field mt-2 font-mono tracking-widest uppercase"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          maxLength={8}
          aria-label="Last block of the Master Key"
          autoComplete="off"
        />
      </label>
      <button className="btn btn-ink w-full" disabled={!ok} onClick={onDone} data-testid="key-saved">
        I’ve saved it. Open my vault
      </button>
    </motion.div>
  );
}

export function Gate({ status, onUnlocked, onQuit }: { status: VaultStatus; onUnlocked: () => void; onQuit: () => void }) {
  const [mode, setMode] = useState<Mode>(status.initialized ? "unlock" : "create");
  const [usePass, setUsePass] = useState(status.has_passphrase_slot);
  const [key, setKey] = useState("");
  const [pass, setPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revealed, setRevealed] = useState<string | null>(null);
  const keyCheck = useKeyCheck(key);

  const switchMode = (m: Mode) => {
    setError(null);
    setMode(m);
  };
  const switchPass = (v: boolean) => {
    setError(null);
    setUsePass(v);
  };

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? (e.status === 401 ? "That key doesn’t open this vault." : e.message) : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  const unlock = () =>
    run(async () => {
      const body = usePass ? { passphrase: pass } : { master_key: keyCheck.state === "valid" ? keyCheck.normalized : key };
      await request("/api/vault/unlock", { method: "POST", json: body });
      setPass("");
      setKey("");
      onUnlocked();
    });

  const create = () =>
    run(async () => {
      const res = await request<{ master_key: string }>("/api/vault/create", { method: "POST", json: newPass ? { passphrase: newPass } : {} });
      setNewPass("");
      setRevealed(res.master_key);
    });

  const importVault = () =>
    run(async () => {
      if (!file || keyCheck.state !== "valid") return;
      await request(`/api/vault/import${status.initialized ? "?replace=true" : ""}`, {
        method: "POST",
        body: file,
        headers: { "Content-Type": "application/octet-stream", "X-LifeVault-Master-Key": keyCheck.normalized },
      });
      setKey("");
      onUnlocked();
    });

  return (
    <div className="grid min-h-dvh place-items-center px-4 py-10">
      <div className="w-full max-w-md">
        <div className="mb-8 flex items-center gap-3">
          <span className="grid h-11 w-11 place-items-center rounded-2xl bg-ink text-saffron shadow-[var(--shadow-card)]">
            <IconVault size={22} />
          </span>
          <div>
            <h1 className="display text-2xl leading-none">LifeVault</h1>
            <p className="text-xs text-ink-faint">Bills, work and wins, encrypted on your own storage.</p>
          </div>
        </div>

        <div className="card p-6 sm:p-7">
          <AnimatePresence mode="wait">
            {revealed ? (
              <RevealKey key="reveal" masterKey={revealed} onDone={onUnlocked} />
            ) : (
              <motion.div key={mode} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: 0.18 }}>
                {mode === "unlock" && (
                  <form onSubmit={(e) => { e.preventDefault(); void unlock(); }} className="space-y-4">
                    <div className="flex items-center gap-2">
                      <IconLock className="text-saffron" />
                      <h2 className="display text-2xl">Vault locked</h2>
                    </div>
                    {status.has_passphrase_slot && (
                      <div className="flex rounded-full bg-paper-2 p-1 text-sm" role="tablist">
                        {[{ v: true, l: "Passphrase" }, { v: false, l: "Master Key" }].map((t) => (
                          <button type="button" key={t.l} role="tab" aria-selected={usePass === t.v} onClick={() => switchPass(t.v)} className={cx("flex-1 rounded-full py-1.5 font-medium transition", usePass === t.v ? "bg-card shadow-[var(--shadow-card)]" : "text-ink-soft")}>
                            {t.l}
                          </button>
                        ))}
                      </div>
                    )}
                    {usePass ? (
                      <input type="password" className="field" value={pass} onChange={(e) => setPass(e.target.value)} placeholder="Passphrase" aria-label="Passphrase" autoFocus autoComplete="current-password" />
                    ) : (
                      <KeyInput value={key} onChange={setKey} autoFocus />
                    )}
                    {error && <p className="text-sm text-brick" role="alert">{error}</p>}
                    <button className="btn btn-ink w-full" disabled={busy || (usePass ? !pass : keyCheck.state !== "valid")} data-testid="unlock">
                      {busy ? "Decrypting…" : "Unlock"}
                    </button>
                  </form>
                )}

                {mode === "create" && (
                  <form onSubmit={(e) => { e.preventDefault(); void create(); }} className="space-y-4">
                    <h2 className="display text-2xl">Start a new vault</h2>
                    <p className="text-sm text-ink-soft">
                      Everything is encrypted with XChaCha20-Poly1305 before it touches disk. You’ll get a Master Key next.
                    </p>
                    <label className="block">
                      <span className="eyebrow mb-1.5 block">Daily passphrase (optional)</span>
                      <input type="password" className="field" value={newPass} onChange={(e) => setNewPass(e.target.value)} placeholder="At least 8 characters" autoComplete="new-password" aria-label="Optional passphrase" />
                      <span className="mt-1 block text-xs text-ink-faint">A quicker way to unlock on this device. The Master Key always works.</span>
                    </label>
                    {error && <p className="text-sm text-brick" role="alert">{error}</p>}
                    <button className="btn btn-ink w-full" disabled={busy || (newPass.length > 0 && newPass.length < 8)} data-testid="create-vault">
                      {busy ? "Generating keys…" : "Create vault"}
                    </button>
                  </form>
                )}

                {mode === "import" && (
                  <form onSubmit={(e) => { e.preventDefault(); void importVault(); }} className="space-y-4">
                    <div className="flex items-center gap-2">
                      <IconKey className="text-indigo" />
                      <h2 className="display text-2xl">Open an existing vault</h2>
                    </div>
                    <p className="text-sm text-ink-soft">Load a <code className="font-mono text-xs">.pvault</code> file on this device with its Master Key.</p>
                    <label
                      className={cx("flex cursor-pointer flex-col items-center gap-1 rounded-xl border-2 border-dashed px-4 py-6 text-center text-sm transition", file ? "border-sage bg-sage-wash/50" : "border-rule hover:border-ink-faint")}
                      onDragOver={(e) => e.preventDefault()}
                      onDrop={(e) => {
                        e.preventDefault();
                        const f = e.dataTransfer.files[0];
                        if (f) setFile(f);
                      }}
                    >
                      <input type="file" accept=".pvault,application/octet-stream" hidden data-testid="import-file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                      {file ? <><b>{file.name}</b><span className="text-xs text-ink-faint">{(file.size / 1024).toFixed(0)} KB · click to change</span></> : <><b>Drop vault.pvault here</b><span className="text-xs text-ink-faint">or click to choose</span></>}
                    </label>
                    <KeyInput value={key} onChange={setKey} />
                    {status.initialized && (
                      <p className="rounded-lg bg-saffron-wash px-3 py-2 text-xs text-ink">
                        This replaces the vault on this device. The current one is kept as an encrypted rollback copy.
                      </p>
                    )}
                    {error && <p className="text-sm text-brick" role="alert">{error}</p>}
                    <button className="btn btn-ink w-full" disabled={busy || !file || keyCheck.state !== "valid"} data-testid="import-vault">
                      {busy ? "Decrypting…" : "Open vault"}
                    </button>
                  </form>
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        {!revealed && (
          <div className="mt-5 flex justify-center gap-4 text-sm text-ink-soft">
            {mode !== "unlock" && status.initialized && <button className="hover:text-ink" onClick={() => switchMode("unlock")}>Unlock this vault</button>}
            {mode !== "create" && !status.initialized && <button className="hover:text-ink" onClick={() => switchMode("create")}>Create a new vault</button>}
            {mode !== "import" && <button className="hover:text-ink" onClick={() => switchMode("import")} data-testid="goto-import">Import from a .pvault file</button>}
            <button className="hover:text-brick" onClick={onQuit} data-testid="gate-quit">Quit</button>
          </div>
        )}
      </div>
    </div>
  );
}
