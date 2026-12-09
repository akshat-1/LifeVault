<div align="center">

# LifeVault

**Bills, work and wins in one private, encrypted vault, on your own computer and your own storage.**

Type what's on your mind, like `Rent ₹18,000 due 5th monthly`, and LifeVault files it, reminds you, and keeps the receipts.
Everything is encrypted with a key that only you hold. No accounts, no cloud service, no telemetry.

[![CI](https://github.com/akshat-1/LifeVault/actions/workflows/ci.yml/badge.svg)](https://github.com/akshat-1/LifeVault/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/akshat-1/LifeVault?sort=semver)](https://github.com/akshat-1/LifeVault/releases/latest)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776ab)
![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-555)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

<img src="docs/images/pulse-light.png" alt="LifeVault Pulse: bills due soon, focus work and recent wins" width="900">

</div>

---

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Install](#install)
  - [Linux](#linux) · [macOS](#macos) · [Windows](#windows) · [From source](#from-source)
- [Running LifeVault](#running-lifevault)
  - [Start at login](#start-at-login)
- [Using LifeVault](#using-lifevault)
- [Sync across devices](#sync-across-devices)
- [Security model](#security-model)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Architecture](#architecture)
- [Known limitations](#known-limitations)
- [License](#license)

## Features

- **Capture in plain language.** One input understands amounts (`₹1,20,000`, `$40`, `500 rs`), dates (`tomorrow`, `next friday`, `5th`, `in 3 weeks`, `12 Mar`), repeats (`monthly`, `every quarter`), people (`Meera owes me ₹2,400`) and `#tags`. Each recognised part is highlighted as you type.
- **Four buckets.**
  - **Bills:** recurring due dates and a payment ledger.
  - **Work:** priorities and status.
  - **Plans:** things to do later.
  - **Wins:** a record of what you finished.
- **Pulse:** what money is due soon, what work needs focus today, and what you shipped this week.
- **Done Vault:** a year-long completion heatmap, spending per month, and one-click Markdown export for standups, weekly reviews or a brag doc.
- **Receipts and documents:** attach PDFs and photos to any item. They are compressed, de-duplicated and stored *inside* the encrypted vault.
- **Encrypted at rest, always.**
  - While unlocked, the database lives only in memory, so no readable copy is ever written to disk.
  - On disk there is one encrypted file, `vault.pvault`, sealed with XChaCha20-Poly1305.
- **Bring your own storage for sync:** any synced folder (Syncthing, Dropbox, a NAS), S3-compatible storage, Google Drive or OneDrive. Only the encrypted file is uploaded. Edits from two devices are merged automatically, with no "conflicted copy" files.
- **Runs locally as a small background service** with a web UI at `http://127.0.0.1:8765`. It auto-locks when idle, and **Quit** only stops the service after everything is saved and synced.
- **Cross-platform:** Linux, macOS and Windows, on Python 3.11+.

## Screenshots

| Capture with live parsing | Item detail, ledger and attachments |
|---|---|
| <img src="docs/images/capture.png" alt="Natural-language capture with highlighted amount, date, repeat and tag" width="440"> | <img src="docs/images/item.png" alt="Bill detail with pay button, schedule and fields" width="440"> |
| **Stream: everything by when it matters** | **Done Vault: a year of finished work** |
| <img src="docs/images/stream.png" alt="Timeline grouped into overdue, this week and later" width="440"> | <img src="docs/images/done-vault.png" alt="Completion heatmap, monthly payments and bucket totals" width="440"> |
| **Dark mode** | **Keys, storage and sync** |
| <img src="docs/images/pulse-dark.png" alt="Pulse in dark mode" width="440"> | <img src="docs/images/vault.png" alt="Vault settings: sync, keys, backup and session" width="440"> |

<p align="center">
  <img src="docs/images/lock.png" alt="Lock screen with live Master Key validation" width="300">
  &nbsp;
  <img src="docs/images/quit.png" alt="Quit dialog listing what is saved before stopping" width="360">
  &nbsp;
  <img src="docs/images/mobile.png" alt="Mobile layout with bottom tabs" width="170">
</p>

## Install

Every platform needs **Python 3.11 or newer**. The release downloads include the web UI already built, so you do **not** need Node.js unless you build from source.

Get the latest release from **[Releases](https://github.com/akshat-1/LifeVault/releases/latest)**:

| Platform | Download |
|---|---|
| Linux, macOS | `lifevault-<version>.tar.gz` |
| Windows | `lifevault-<version>-windows.zip` |

Each release also lists `SHA256SUMS.txt` so you can verify the download.

### Linux

```bash
# 1. Python 3.11+ (most current distros already have it)
sudo apt install python3 python3-venv        # Debian 12+ / Ubuntu 24.04+
# Ubuntu 22.04 ships 3.10: sudo apt install python3.11 python3.11-venv
# sudo dnf install python3                   # Fedora
# sudo pacman -S python                      # Arch

# 2. Download, verify and unpack
curl -LO https://github.com/akshat-1/LifeVault/releases/latest/download/lifevault-0.1.0.tar.gz
curl -LO https://github.com/akshat-1/LifeVault/releases/latest/download/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt
tar xzf lifevault-0.1.0.tar.gz && cd lifevault-0.1.0

# 3. One-time setup: creates backend/.venv and installs dependencies
./lifevault setup

# 4. Run it in the background and open the browser
./lifevault start --open
```

> **Cloud sync on Linux** stores credentials in your desktop keyring (GNOME Keyring or KWallet via Secret Service). On a headless server without a keyring, use the folder provider, which needs no credentials. LifeVault never falls back to storing secrets in plain text.

### macOS

```bash
# 1. Python 3.11+ — via Homebrew (or the installer from python.org)
brew install python@3.12

# 2. Download, verify and unpack
curl -LO https://github.com/akshat-1/LifeVault/releases/latest/download/lifevault-0.1.0.tar.gz
curl -LO https://github.com/akshat-1/LifeVault/releases/latest/download/SHA256SUMS.txt
shasum -a 256 --check --ignore-missing SHA256SUMS.txt
tar xzf lifevault-0.1.0.tar.gz && cd lifevault-0.1.0

# 3. Setup and run
./lifevault setup
./lifevault start --open
```

Credentials for cloud sync go into the macOS Keychain.

### Windows

1. Install **Python 3.11+** from [python.org](https://www.python.org/downloads/windows/) (tick *"Add python.exe to PATH"*), or run:
   ```powershell
   winget install Python.Python.3.12
   ```
2. Download `lifevault-<version>-windows.zip` from [Releases](https://github.com/akshat-1/LifeVault/releases/latest) and verify it:
   ```powershell
   Get-FileHash .\lifevault-0.1.0-windows.zip -Algorithm SHA256   # compare with SHA256SUMS.txt
   ```
3. Unzip it, open **PowerShell** in the folder, and run:
   ```powershell
   .\lifevault setup
   .\lifevault start --open
   ```
   In Command Prompt, drop the `.\` (`lifevault setup`).

Credentials for cloud sync go into Windows Credential Manager.

### From source

Building from source additionally needs **Node.js 20+** for the web UI.

```bash
git clone https://github.com/akshat-1/LifeVault.git
cd LifeVault
./lifevault setup          # Windows: .\lifevault setup
./lifevault start --open
```

`setup` creates `backend/.venv`, installs the backend, and builds the web UI. To use a Python of your choice instead, set `LIFEVAULT_PYTHON=/path/to/python`.

## Running LifeVault

LifeVault runs as a small background service bound to `127.0.0.1` (this computer only). Control it with the launcher: `./lifevault` on Linux/macOS, `lifevault` on Windows.

| Command | What it does |
|---|---|
| `start [--open]` | Start in the background, print the URL, optionally open the browser |
| `stop [--force]` | Save, sync, lock and stop (see [Quit](#quitting-safely)) |
| `restart` | `stop`, then `start` |
| `status` | Show whether it's running, its URL and PID (exit code 3 if stopped) |
| `open` | Open the running instance in your browser |
| `logs` | Follow the log file (Linux/macOS) |
| `run` | Run in the foreground; Ctrl+C stops it |

Options such as `--port 9000`, `--data-dir /path`, `--strict-port` and `--log-level debug` are passed through to the service.

**Port already in use?** If `8765` is taken, LifeVault automatically uses the next free port (8766, 8767, …) and prints the URL. Pass `--strict-port` to fail instead.

### Quitting safely

The **Quit** button (in the sidebar, the Vault page, and the lock screen) and `lifevault stop` both follow the same steps:

1. **Save to disk.** Any in-memory change is written to the encrypted `vault.pvault`. If this fails, for example because the disk is full, LifeVault **refuses to quit** and keeps your data in memory.
2. **Upload.** If sync is set up, pending changes are pushed. If the storage is unreachable, LifeVault asks first. You can then *Quit without uploading*, or `stop --force`; the changes stay saved locally and upload next time.
3. **Lock.** The encryption key is wiped from memory, and the service exits.

### Start at login

<details>
<summary><b>Linux (systemd user service)</b></summary>

Create `~/.config/systemd/user/lifevault.service`, replacing the path with your install folder:

```ini
[Unit]
Description=LifeVault
After=default.target

[Service]
ExecStart=%h/Apps/lifevault-0.1.0/lifevault run
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now lifevault
```

`systemctl --user stop lifevault` sends SIGTERM, which also saves and locks the vault before exiting.
</details>

<details>
<summary><b>macOS (launchd agent)</b></summary>

Create `~/Library/LaunchAgents/com.lifevault.agent.plist`, replacing the path with your install folder:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.lifevault.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOU/Apps/lifevault-0.1.0/lifevault</string>
    <string>run</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.lifevault.agent.plist
```
</details>

<details>
<summary><b>Windows (Task Scheduler)</b></summary>

```powershell
$dir = "$env:USERPROFILE\Apps\lifevault-0.1.0"
$action = New-ScheduledTaskAction -Execute "$dir\lifevault.cmd" -Argument "start" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "LifeVault" -Action $action -Trigger $trigger
```
</details>

## Using LifeVault

### First run: your Master Key

When you create a vault, LifeVault shows a **Master Key** like `LVK1-V3YV-PLRK-…`. This is the *only* way to open your vault on a new device or recover it.

- **Write it down or put it in a password manager.** It cannot be recovered, and nobody (including the authors) can reset it.
- It has a built-in checksum, so typos are caught instantly on the lock screen, before anything is decrypted.
- You can also set a **passphrase** for quicker daily unlocking. The Master Key always works too.
- If the key may have leaked, use **Vault → Keys → Rotate**.

### Capture syntax

Press **Ctrl+K** (⌘K on macOS), or the **+** button on mobile, and type:

| You type | LifeVault understands |
|---|---|
| `Rent ₹18,000 due 5th monthly #rent` | Bill · ₹18,000 · next 5th · repeats monthly · tag `rent` |
| `Fix login bug #work tomorrow` | Work item · due tomorrow |
| `Meera owes me ₹2,400 for concert tickets` | Money owed **to** you, from Meera |
| `Pay Asha ₹4,200 for tuition by 15th` | Bill · payable to Asha |
| `done: shipped v1` | Logged as a finished **win** |
| `Plan Goa trip #plan next month` | Plan · due in a month |
| `/login` | Full-text search across titles, notes, tags and people |

- **Enter** captures the item; **Ctrl+Enter** (⌘↵) logs it as already done.
- Hashtags also route to buckets:
  - Bill: `#bill` `#rent` `#iou` `#pay`
  - Work: `#work` `#job` `#pr` `#bug`
  - Plan: `#plan` `#trip` `#goal`
  - Win: `#win` `#done`
- You can always override the bucket with the chips under the input.

### Paying bills

Open a bill and press **Pay**. The payment is added to the item's ledger. Recurring bills roll forward to their next due date; one-off bills are marked settled.

### Backups and moving to a new device

**Vault → Backup → Export .pvault** downloads your encrypted vault. On another computer, choose **Import from a .pvault file** on the lock screen, then paste your Master Key.

## Sync across devices

Set this up under **Vault → Sync**. LifeVault only ever writes **one encrypted file** (`vault.pvault`) to your storage, so the storage provider sees nothing but ciphertext.

| Provider | Setup |
|---|---|
| **Folder** | Any folder another tool keeps in sync: Syncthing, Dropbox, iCloud Drive, a NAS share, a USB stick. No credentials needed. |
| **S3-compatible** | AWS S3, MinIO, Cloudflare R2, Backblaze B2: bucket, region/endpoint, and an access key (kept in your OS keychain). The backend must support conditional writes (`If-Match`). |
| **Google Drive** | Uses the hidden *app data* folder. Create an OAuth client (*Desktop app*) in Google Cloud Console, then paste its client ID and secret. |
| **OneDrive** | Uses the app folder. Register an app in Microsoft Entra with redirect URI `http://127.0.0.1:8765/api/sync/oauth/callback`, then paste the client ID. |

Changes sync a few seconds after you stop typing, when you unlock, and periodically in the background.

When two devices edit while offline, their changes are **merged, not overwritten**:
- **Items:** the most recent edit to each item wins.
- **Payments and attachments:** combined from both devices.
- **Deletions:** respected on both.

Before each merge, LifeVault keeps an encrypted rollback copy of the previous state (the newest 5 are kept).

> **OAuth redirect and ports:** the redirect URI includes the port. If you use Drive or OneDrive, keep a fixed port with `--port 8765 --strict-port` so the redirect URI you registered keeps working.

## Security model

| | |
|---|---|
| **Vault file** | `PVLT v2` container: zstd-compressed SQLite, encrypted with **XChaCha20-Poly1305**. The header is authenticated, and every save uses a fresh nonce. |
| **Keys** | A random 256-bit data key, wrapped by your Master Key (HKDF-SHA256) and optionally by your passphrase (**Argon2id**, 64 MiB, t=3). |
| **At rest** | While unlocked, data lives **only in memory**. Uploads are never written to temp files. The only files on disk are `vault.pvault`, encrypted rollback copies, and `device.json` (non-secret IDs). |
| **Locking** | Locks automatically after 15 idle minutes, and on Quit. Locking saves, closes the in-memory database and overwrites the key. |
| **Local web API** | Listens on loopback only. A custom request header plus Origin and Host checks block cross-site requests and DNS rebinding. Responses use strict CSP and `no-store`. Attachments are served sandboxed. |
| **Browser** | The UI never uses `localStorage`, `sessionStorage`, IndexedDB or cookies. This is enforced by lint rules and a scan of the built bundle. |
| **Credentials** | Cloud credentials live in the OS keychain and are never stored in the vault, in logs or on disk. |
| **Logs** | The access log is off, so search queries never reach a log file. |

**What it doesn't protect against:**
- Malware already running as your user while the vault is unlocked.
- Someone who has both your vault file *and* your Master Key.
- Python cannot guarantee that every copy of a key is erased from memory; LifeVault wipes the copies it controls.

## Configuration

Settings come from command-line flags or environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `LIFEVAULT_DATA_DIR` | OS data folder (below) | Where `vault.pvault`, logs and rollbacks live |
| `LIFEVAULT_PORT` | `8765` | Preferred port (falls back to the next free one) |
| `LIFEVAULT_HOST` | `127.0.0.1` | Bind address. Anything other than loopback needs `--allow-remote` |
| `LIFEVAULT_TZ` | system zone | Time zone used for "due 5th" and "end of day" |
| `LIFEVAULT_ATTACHMENT_LIMIT_MB` | `25` | Per-file attachment limit |
| `LIFEVAULT_NOTIFY` | off | `1` enables desktop notifications for due bills |
| `LIFEVAULT_PYTHON` | auto | Python interpreter the launcher uses |

Default data folders:

| OS | Path |
|---|---|
| Linux | `~/.local/share/lifevault` |
| macOS | `~/Library/Application Support/lifevault` |
| Windows | `%LOCALAPPDATA%\lifevault` |

## Troubleshooting

| Problem | Fix |
|---|---|
| `Port 8765 is in use; using 8766 instead` | This is informational. Open the printed URL, or free the port. `lifevault status` always shows the current URL. |
| `Another LifeVault is already running on …` | One service per data folder. Run `lifevault status` to find it, or `lifevault stop` to stop it. |
| *"Checksum doesn't match"* on the lock screen | The Master Key has a typo; the checksum catches nearly all of them. Look for `0`/`O` and `1`/`I` (only A–Z and 2–7 appear in keys). |
| Cloud sync says *credential store unavailable* | No secure keyring was found (common on headless Linux). Install and unlock GNOME Keyring or KWallet, or use the Folder provider. |
| Quit says *"Saved on this device, but not uploaded"* | Your storage is unreachable. Choose *Quit without uploading* (or `stop --force`); the changes upload next time. |
| Quit refuses: *"Could not save the vault to disk"* | Free some disk space or fix the folder's permissions, then try again. Your data is still safe in memory. |
| `LifeVault failed to start` | `start` prints the last log lines. The full log is in `<data dir>/logs/lifevault.log`. |

## Development

```bash
# Backend: Python 3.11+
cd backend
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q                                         # ~180 tests: crypto, sync merge, providers, API
ruff check app tests && ruff format --check app tests && mypy app

# Frontend: Node 20+
cd ../frontend
npm ci
npm run build                                     # tsc + vite + no-browser-storage bundle check
npx eslint .
npx playwright install chromium
LIFEVAULT_PYTHON=../backend/.venv/bin/python npx playwright test   # full end-to-end flow

# Hot-reload UI development
LIFEVAULT_DEV_ORIGINS=http://127.0.0.1:5173 python -m app run    # in backend/
npm run dev                                                        # in frontend/
```

The Playwright smoke test starts two real backend instances and covers:
- create a vault, capture items, attach a file, pay a bill
- lock, and scan the disk for any plaintext
- export, then cold-load the vault on a blank "second device"
- quit from the UI

Release archives are built with `python scripts/package_release.py`. Pushing a `v*` tag builds and publishes them through GitHub Actions.

<details>
<summary><b>Project layout</b></summary>

```
backend/app/
  api/          FastAPI routes, security middleware (CSRF, Host, 423 lock gate), quit
  crypto/       Master Key (LVK1), Argon2id/HKDF, XChaCha20-Poly1305, PVLT container
  db/           schema, HLC clock, items/payments/attachments repositories, FTS5 search
  parser/       deterministic natural-language capture grammar
  providers/    folder, S3, Google Drive, OneDrive, OAuth (PKCE), OS keyring
  sync/         sync engine, deterministic 2-device merge, rollback ring
  vault/        in-memory session, debounced encrypted persister, lifecycle
  daemon.py     background start/stop/status
frontend/src/   React 19 + TypeScript UI (Omni-Bar, Pulse, Stream, Done Vault, Vault)
lifevault       launcher for Linux/macOS (lifevault.cmd for Windows)
```
</details>

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser (127.0.0.1 only)"]
    UI["React UI<br/>no persistent storage"]
  end
  subgraph Service["LifeVault service (Python)"]
    API["FastAPI<br/>CSRF · Host · lock gate"]
    MEM[("SQLite<br/>in memory only")]
    P["Persister<br/>debounced, encrypted"]
    S["Sync engine<br/>merge · retry · rollback"]
  end
  DISK[["vault.pvault<br/>XChaCha20-Poly1305"]]
  CLOUD[("Your storage<br/>Folder · S3 · Drive · OneDrive")]
  KEY{{"OS keychain<br/>cloud credentials"}}

  UI <-- "JSON over loopback" --> API
  API <--> MEM
  MEM --> P --> DISK
  MEM <--> S
  S <-- "encrypted file only,<br/>conditional writes" --> CLOUD
  S -.-> KEY
```

## Known limitations

- A monthly bill due on the 29th–31st keeps the shorter day after it passes a short month (for example 31 → 28 → 28).
- Amounts are stored as decimals rather than integer minor units; they are rounded to 2 places.
- Google Drive has no true compare-and-swap. Two devices uploading in the same instant could race, and LifeVault narrows that window with a revision check before each write.
- Some S3-compatible backends don't honour conditional writes (`If-Match`); check yours before relying on it.

## License

[MIT](LICENSE) © 2026 Akshat Porwal
