# LifeVault — Implementation Plan

## 0. Project Overview & Two-Zone Governance

**LifeVault** is a private, local-first personal operations tool for tracking **bills & payments**, **pending job work**, **future plans**, and a searchable **Done Vault** of past accomplishments—complete with embedded file attachments and zero-knowledge encrypted auto-sync to user-provided cloud storage (Google Drive, Microsoft OneDrive, AWS S3 / R2 / B2, or a local folder).

This specification is divided into two strict zones:

1. **Deterministic Zone (Sections 1–5 & 7):** Data schema, natural-language parsing, copy-in lossless compression, `.pvault` v2 cryptography, portable Master Key slots, BYOS auto-sync, merge rules, and automated test gates. **Follow every invariant strictly—zero improvisation.**
2. **Stochastic Zone (Section 6):** Frontend UI/UX direction, loose spatial territories, and interaction feel. **Exercise creative freedom** over aesthetics, layout rhythm, typography, color palette, and micro-interactions while honoring the hard privacy guardrails.

---

## 1. System Architecture, Stack & Security Boundary

### Recommended Stack
* **Backend & Sync Engine:** Python 3.11+
  * Web/API: `fastapi`, `uvicorn`, `pydantic`
  * Database: built-in `sqlite3` (with `FTS5` enabled)
  * Cryptography & Compression: `pynacl` (`XChaCha20-Poly1305` 192-bit nonce AEAD), `cryptography` (`HKDF-SHA256`), `argon2-cffi` (`Argon2id`), `zstandard` (`zstd` lossless compression)
  * Cloud & Credentials: `httpx` (Google Drive / OneDrive OAuth2 PKCE + REST), `boto3` (S3-compatible providers), `keyring` (OS credential store), `platformdirs` (OS data paths)
  * Parsing & Testing: `dateparser`, `pytest`, `pytest-asyncio`, `moto` (S3 mocking), `respx` (HTTP mocking)
* **Frontend:** React + TypeScript + Vite. Styling, icon, charting, and animation libraries (Tailwind CSS, Radix/shadcn, Framer Motion, custom CSS, etc.) are open to agent choice in Section 6.

### Target Repository Layout
```text
lifevault/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, loopback binding, startup/shutdown hooks
│   │   ├── config.py            # Paths (via platformdirs), limits, runtime flags
│   │   ├── db/                  # SQLite schema, migrations, FTS5, repositories
│   │   ├── parser/              # Deterministic natural-language quick-capture parser
│   │   ├── crypto/              # PVLT v2 container, LVK1 Master Key, Argon2id, zstd
│   │   ├── sync/                # Debouncer, VACUUM snapshot, LWW merge, rollback ring
│   │   ├── providers/           # StorageProvider ABC + local, s3, gdrive, onedrive
│   │   ├── scheduler/           # Recurring bill rollover & local reminder checks
│   │   └── api/                 # FastAPI routers & Pydantic schemas
│   └── tests/                   # Unit, crypto tamper, cold-load, and 2-device sync tests
├── frontend/                    # Creative UI zone (React + TypeScript + Vite)
├── .gitignore                   # Must ignore *.db, *.db-wal, *.db-shm, *.pvault, *.key, .env
└── IMPLEMENTATION_PLAN.md
```

### Runtime Security Boundary
* **Loopback-Only Default:** Bind `uvicorn` strictly to `127.0.0.1` by default. Support an explicit opt-in CLI/env flag (e.g., `--host <tailscale-ip>`) for private VPN phone access; never default to `0.0.0.0`.
* **Out-of-Repo Data Directory:** Store all user runtime state (`vault.db`, rollback snapshots, temporary merge files) outside the Git repository under `platformdirs.user_data_dir("lifevault")` (overridable via `LIFEVAULT_DATA_DIR` for isolated tests).
* **No Plaintext Secrets:** Never persist the Master Key, passphrase, unwrapped Vault DEK, OAuth refresh tokens, or AWS secret keys in plaintext files, SQLite tables, or logs. Store cloud credentials exclusively in the OS keyring (`keyring`).
* **Locked-State Enforcement:** When the vault is locked (on startup before unlock, or after manual/idle lock), clear the in-memory DEK immediately and reject all data endpoints with `HTTP 423 Locked`.

---

## 2. Deterministic Zone: SQLite Schema, Embedded Attachments & Parser

### A. Unified SQLite Schema (`backend/app/db/schema.sql`)
Enable `PRAGMA foreign_keys = ON;` and `PRAGMA journal_mode = WAL;` on every working database connection.

```sql
-- 1. Unified items across all 4 life buckets
CREATE TABLE items (
    id TEXT PRIMARY KEY,                                  -- UUIDv4
    bucket TEXT NOT NULL CHECK (bucket IN ('bill', 'work', 'plan', 'win')),
    title TEXT NOT NULL,
    notes TEXT DEFAULT '',                                -- Markdown supported
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'waiting', 'done')),
    priority TEXT DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high')),
    tags TEXT NOT NULL DEFAULT '[]',                      -- JSON array of strings
    links TEXT NOT NULL DEFAULT '[]',                     -- JSON array of {"label","url"}

    -- Time anchors (ISO-8601 UTC strings)
    due_date TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,                                      -- Soft-delete tombstone (never hard-delete synced rows immediately)

    -- Financial fields (nullable for non-bill buckets)
    amount REAL,
    currency TEXT DEFAULT 'INR',
    direction TEXT CHECK (direction IN ('payable', 'receivable')),
    counterparty TEXT,
    recurrence TEXT DEFAULT 'none' CHECK (recurrence IN ('none', 'weekly', 'monthly', 'quarterly', 'yearly')),

    -- Sync conflict resolution metadata
    device_id TEXT NOT NULL,
    hlc_ts TEXT NOT NULL                                  -- Hybrid Logical Clock string for deterministic LWW
);

-- 2. Immutable append-only payment & IOU ledger
CREATE TABLE payment_history (
    id TEXT PRIMARY KEY,                                  -- UUIDv4
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    paid_at TEXT NOT NULL,                                -- ISO-8601 UTC
    method TEXT,                                          -- e.g., UPI, Credit Card, Bank Transfer
    note TEXT DEFAULT '',
    device_id TEXT NOT NULL
);

-- 3. Copy-in, content-addressed, losslessly compressed attachment storage
--    Embedded directly inside SQLite so files survive local OS deletion and travel inside vault.pvault
CREATE TABLE attachment_blobs (
    raw_sha256 TEXT PRIMARY KEY,                          -- Hex SHA-256 of original uncompressed bytes
    raw_size_bytes INTEGER NOT NULL,
    stored_size_bytes INTEGER NOT NULL,
    compression TEXT NOT NULL CHECK (compression IN ('zstd', 'none')),
    data BLOB NOT NULL,                                   -- Losslessly compressed or raw bytes
    created_at TEXT NOT NULL
);

-- 4. Attachment metadata linked to items
CREATE TABLE attachments (
    id TEXT PRIMARY KEY,                                  -- UUIDv4
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,                              -- Stored only inside encrypted DB
    mime_type TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL REFERENCES attachment_blobs(raw_sha256),
    added_at TEXT NOT NULL,
    deleted_at TEXT,                                      -- Soft-delete tombstone
    device_id TEXT NOT NULL
);

-- 5. Local sync state (excluded from remote merge; local per-device metadata)
CREATE TABLE sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    vault_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    provider_id TEXT,                                     -- 'local_folder' | 's3' | 'gdrive' | 'onedrive' | NULL
    remote_path TEXT DEFAULT 'vault.pvault',
    last_synced_etag TEXT,
    last_synced_at TEXT,
    last_rev INTEGER NOT NULL DEFAULT 0,
    is_dirty INTEGER NOT NULL DEFAULT 0
);

-- 6. Instant Full-Text Search (FTS5) kept in sync via triggers
CREATE VIRTUAL TABLE items_fts USING fts5(
    title, notes, tags, counterparty,
    content='items', content_rowid='rowid'
);
```

*Create `AFTER INSERT`, `AFTER UPDATE`, and `AFTER DELETE` triggers to keep `items_fts` synchronized automatically. Exclude rows with `deleted_at IS NOT NULL` from normal search queries.*

### B. Recurring Bill Rollover Invariant
When a user marks a `bill` item as paid:
1. Atomically insert a new row into `payment_history` (recording amount paid, timestamp, payment method, and optional note).
2. If `recurrence == 'none'`, set `items.status = 'done'` and `items.completed_at = now`.
3. If `recurrence != 'none'`, keep `items.status = 'pending'` and advance `items.due_date` accurately to the next cycle (`weekly`, `monthly` clamping end-of-month safely e.g. Jan 31 -> Feb 28/29, `quarterly`, `yearly`). Update `updated_at` and `hlc_ts`.

### C. Copy-In Lossless Attachment Pipeline (Survives Source File Deletion)
1. **Immediate Ingest:** On upload/attach, read the complete raw file bytes into memory and compute `raw_sha256`. Never store or rely on local OS file paths after ingest.
2. **Deduplication:** If `raw_sha256` already exists in `attachment_blobs`, insert only the metadata row in `attachments` pointing to the existing blob.
3. **Adaptive Zero-Loss Compression (No-Inflation Guard):**
   * Compress raw bytes using `zstandard.ZstdCompressor(level=6)`.
   * If `len(compressed) <= int(len(raw) * 0.98)`, store `compressed` with `compression = 'zstd'`.
   * Otherwise (e.g., already-compressed JPEG/PNG/ZIP/compressed PDF), store `raw` with `compression = 'none'` so files never bloat.
4. **Bit-Exact Verification on Read:** When serving an attachment, decompress if `compression == 'zstd'`, recompute SHA-256, and assert equality with `raw_sha256` before streaming bytes to the client.
5. **Size Guardrails:** Enforce a configurable per-attachment soft limit (default **25 MB**, returning `HTTP 413` with a clear message if exceeded) and expose a warning flag in the vault status API if total database size exceeds **150 MB**.
6. **Safe Garbage Collection:** Only prune unreferenced rows in `attachment_blobs` when no live row AND no tombstone row newer than 90 days in `attachments` references that `raw_sha256`.

### D. Deterministic Natural-Language Quick-Capture Parser (`backend/app/parser/`)
Expose `POST /api/parse` (read-only preview) so the frontend can display live extracted pills as the user types:
* **Status & Done Prefix:** Leading `done:`, `finished:`, or `completed:` sets `status = 'done'`, `completed_at = now`, and defaults `bucket = 'win'` (unless `#work` / `#bill` / `#plan` is specified).
* **Hashtags & Bucket Routing:** Extract `#tags`. Route `#bill`, `#rent`, `#iou`, `#pay` -> `bill`; `#work`, `#job`, `#pr`, `#bug` -> `work`; `#plan`, `#trip`, `#goal` -> `plan`; `#win`, `#done` -> `win`.
* **Currency & Direction:** Extract currency symbols/codes (`₹`, `Rs`, `INR`, `$`, `USD`, `€`, `EUR`) and numeric amounts. Patterns like `<Name> owes <amount>` or `owed by <Name>` set `direction = 'receivable'` and `counterparty = <Name>`; default bill direction is `'payable'`.
* **Dates & Recurrence:** Parse relative dates (`tomorrow`, `next Friday`, `due 5th`, `next month`) and recurrence keywords (`weekly`, `monthly`, `quarterly`, `yearly`).
* **Clean Title:** Strip parsed metadata tokens cleanly to produce a readable `title`, returning both the structured object and the parsed token spans.

---

## 3. Deterministic Zone: Single-File `.pvault` v2 Crypto & Portable Master Key

All user data—tables, history, and embedded attachments—serializes into **one self-contained encrypted file** (`vault.pvault`). Anyone possessing `vault.pvault` and its **Master Key** can load the entire vault on a brand-new machine with zero prior state, no local passphrase, and no cloud credentials.

### A. Key Hierarchy & Checksummed Master Key
1. **Vault DEK (Data Encryption Key):** Cryptographically random 256-bit key (`os.urandom(32)`) generated once at vault creation. Encrypts the compressed SQLite snapshot.
2. **Slot 1 — Portable Master Key (Mandatory):**
   * Generate 32 random bytes (`256 bits`).
   * Encode using RFC 4648 Base32 (uppercase, no padding) with a 2-byte SHA-256 checksum appended before encoding, grouped into hyphenated 4-character blocks prefixed with `LVK1-` (e.g., `LVK1-XXXX-XXXX-...`).
   * Validate the prefix and checksum *before* attempting decryption so copy-paste typos produce an immediate, clear error.
   * Derive a 256-bit wrapping key via `HKDF-SHA256(ikm=master_key_bytes, salt=vault_id.encode("utf-8"), info=b"lifevault-master-wrap-v2")` and wrap the Vault DEK with `XChaCha20-Poly1305` (fresh 24-byte random nonce).
3. **Slot 2 — Local Passphrase (Optional Daily Convenience):**
   * Derive a 256-bit wrapping key from the user's passphrase via **Argon2id** (random 16-byte salt; recommended baseline `time_cost=3`, `memory_cost=65536` KiB, `parallelism=4`, stored explicitly in the slot metadata so future versions can tune parameters).
   * Wrap the *same* Vault DEK with `XChaCha20-Poly1305` (fresh 24-byte random nonce).

### B. Binary Container Layout (`PVLT` v2)
```text
+-------------------------------------------------------------------------+
| Bytes 0..5   | Magic + Version   | b"PVLT\x00\x02"                      |
| Bytes 6..7   | Flags (uint16 BE) | bit 0 = 1 (zstd-compressed payload)  |
| Bytes 8..11  | Header Len (u32)  | Big-endian byte length N             |
| Bytes 12..M  | Canonical JSON    | UTF-8 JSON (M = 12 + N):             |
|              | Header            | {                                    |
|              |                   |   "vault_id": "<uuid>",              |
|              |                   |   "rev": 12,                         |
|              |                   |   "cipher": "xchacha20-poly1305",    |
|              |                   |   "compression": "zstd",             |
|              |                   |   "payload_nonce": "<base64-24B>",   |
|              |                   |   "key_slots": [                     |
|              |                   |     {                                |
|              |                   |       "type": "master_key",          |
|              |                   |       "nonce": "<base64-24B>",       |
|              |                   |       "wrapped_dek": "<base64>"      |
|              |                   |     },                               |
|              |                   |     {                                |
|              |                   |       "type": "passphrase",          |
|              |                   |       "kdf": "argon2id",             |
|              |                   |       "salt": "<base64-16B>",        |
|              |                   |       "params": {"t":3,"m":65536,"p":4},|
|              |                   |       "nonce": "<base64-24B>",       |
|              |                   |       "wrapped_dek": "<base64>"      |
|              |                   |     }                                |
|              |                   |   ]                                  |
|              |                   | }                                    |
| Bytes M..End | AEAD Ciphertext   | XChaCha20-Poly1305(                  |
|              | + 16B Poly1305    |   key = DEK,                         |
|              |   Auth Tag        |   nonce = payload_nonce (fresh 24B), |
|              |                   |   plaintext = zstd(sqlite_bytes),    |
|              |                   |   aad = raw_bytes[0 : 12 + N]        |
|              |                   | )                                    |
+-------------------------------------------------------------------------+
```

**Strict Cryptographic Invariants:**
* Always pass the exact raw prefix `raw_bytes[0 : 12 + N]` (magic, version, flags, header length, and JSON header) as **AAD** during payload encryption and decryption. Flipping any single bit in the header or ciphertext must fail authentication immediately.
* Generate a fresh 24-byte random `payload_nonce` on every vault save/sync.
* Never reuse a nonce under the same key for either DEK wrapping or payload encryption.

### C. Cold-Load Sharing & Master Key Rotation
* **Cold-Load / Import Vault (`POST /api/vault/import`):** Given *only* a `.pvault` file and a valid `LVK1-...` Master Key on a fresh machine with no existing database or cloud config:
  1. Validate magic bytes (`PVLT\x00\x02`) and Master Key checksum.
  2. Unwrap the DEK from the `master_key` slot and decrypt/authenticate the payload with AAD verification.
  3. Decompress `zstd` bytes and write cleanly into the local working `vault.db`.
  4. Initialize a fresh local `device_id` in `sync_state` (preserving `vault_id` and `last_rev`) and unlock the session immediately.
* **Rotate Master Key (`POST /api/vault/rotate-master-key`):** Generate a new `LVK1-...` Master Key (and optionally re-key the DEK if forking away from a previously shared copy), re-encrypt the `.pvault` container, trigger sync if connected, and return the new Master Key once to the user.

---

## 4. Deterministic Zone: BYOS Storage Adapters & Auto-Sync Engine

### A. Minimal 5-Method `StorageProvider` Contract (`backend/app/providers/base.py`)
```python
class StorageProvider(ABC):
    provider_id: str

    @abstractmethod
    async def stat(self, remote_path: str) -> RemoteMeta:
        """Returns exists, etag, size_bytes, modified_at without downloading payload."""

    @abstractmethod
    async def download(self, remote_path: str) -> tuple[bytes, str]:
        """Returns (raw_bytes, etag)."""

    @abstractmethod
    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        """
        Uploads ONLY if remote ETag matches expected_etag (or file does not exist when None).
        Raises PreconditionFailedError (HTTP 412 equivalent) on mismatch.
        Returns new etag.
        """

    @abstractmethod
    async def list(self, prefix: str) -> list[str]: ...

    @abstractmethod
    async def delete(self, remote_path: str) -> None: ...
```

### B. Required Provider Adapters
1. **`LocalFolderProvider`:** Atomic write via temp file in target directory + `os.replace()`. Uses file SHA-256 as ETag and enforces `expected_etag` under a lockfile. (Works out of the box with Syncthing, Dropbox/iCloud/Drive desktop folders, and offline test suites.)
2. **`S3Provider`:** Compatible with AWS S3, Cloudflare R2, Backblaze B2, and MinIO via custom `endpoint_url`. Uses `HeadObject` for ETag and native conditional `PutObject` (`IfMatch` when `expected_etag` is set; `IfNoneMatch='*'` when `None`). Credentials stored in OS keyring.
3. **`GoogleDriveProvider`:** Uses OAuth 2.0 PKCE scoped strictly to `https://www.googleapis.com/auth/drive.appdata` (hidden `appDataFolder`). Checks `headRevisionId` / `md5Checksum` prior to update and stores refresh token in OS keyring.
4. **`OneDriveProvider`:** Uses Microsoft Graph OAuth 2.0 PKCE scoped to `Files.ReadWrite.AppFolder` (`/me/drive/special/approot`). Uses native HTTP `If-Match: <eTag>` header on uploads and stores refresh token in OS keyring.

### C. Single-File Auto-Sync & Row-Level Merge Loop (`backend/app/sync/`)
Because all attachments live inside `attachment_blobs`, auto-sync manages **only one remote file (`vault.pvault`)**:

1. **Debounce Local Writes:** Any mutating API call marks `sync_state.is_dirty = 1` and schedules a background sync after a **3–5 second debounce** window.
2. **Remote Metadata Check (`stat`):** Fetch remote `etag`. If `remote.exists` and `remote.etag != sync_state.last_synced_etag`, pull before pushing.
3. **Pull, Verify & Backup Ring:**
   * Download remote `vault.pvault`, authenticate + decrypt + decompress into a temporary SQLite file.
   * Before modifying local `vault.db`, save a copy of local `vault.db` into a **5-snapshot local rollback ring** (`rollbacks/pre_merge_<ts>.db`).
4. **Deterministic Row-Level Merge (Inside a Single SQLite Transaction):**
   * `items`: Compare by `id`. Keep the row with the greater `(hlc_ts, device_id)` tuple—including `deleted_at` tombstones so deletions propagate reliably across devices.
   * `payment_history`: Set union by `id` (`INSERT OR IGNORE`).
   * `attachment_blobs`: Content-addressed union by `raw_sha256` (`INSERT OR IGNORE`).
   * `attachments`: Union by `id`; if both devices hold the same `id`, preserve `deleted_at` if either tombstoned it (or LWW by timestamp).
   * Rebuild/refresh `items_fts` for merged rows.
5. **Clean Snapshot, Compress & Conditional Upload:**
   * Snapshot the local database atomically using `VACUUM INTO '<temp_snapshot.db>'` (never copy live WAL files).
   * Losslessly compress snapshot bytes with `zstd` (level 3–6), increment `rev`, encrypt as `PVLT\x00\x02` with a fresh 24-byte nonce, and call `upload_conditional("vault.pvault", ciphertext, expected_etag)`.
   * On `PreconditionFailedError` (`HTTP 412`), loop back to Step 2 and retry up to **3 times with jittered backoff** before surfacing a non-blocking sync warning.
   * On success, update `sync_state.last_synced_etag`, `last_synced_at`, `last_rev`, and clear `is_dirty = 0`.
   * Also write a local encrypted mirror copy `vault.pvault` inside the app-data directory so the user can grab/share their latest encrypted file even while offline.

---

## 5. Deterministic Zone: Local API & Background Scheduler

### Core FastAPI Route Groups (`backend/app/api/`)
* **Vault Lifecycle (Always Accessible):**
  * `GET /api/vault/status` — initialized?, locked?, sync state, vault size warning flag.
  * `POST /api/vault/create` — creates new vault, returns one-time `LVK1-...` Master Key (optional passphrase).
  * `POST /api/vault/unlock` — accepts either Master Key or local passphrase.
  * `POST /api/vault/lock` — wipes in-memory DEK immediately.
  * `POST /api/vault/import` — cold-loads a shared `.pvault` file + `LVK1-...` Master Key.
  * `GET /api/vault/export` — streams the current encrypted `vault.pvault` file for sharing/backup.
  * `POST /api/vault/rotate-master-key` — rotates Master Key (with optional DEK re-key flag).
* **Data Routes (Require Unlocked Vault; Return `423 Locked` Otherwise):**
  * `POST /api/parse` — live natural-language Quick-Capture preview.
  * `GET/POST/PATCH/DELETE /api/items` — CRUD, filtering by bucket/status/date/tag, and `FTS5` search (`?q=...`).
  * `POST /api/items/{id}/pay` — atomic payment ledger entry + recurring due-date rollover.
  * `GET /api/payments` — payment audit history and monthly totals.
  * `POST /api/items/{id}/attachments`, `GET /api/attachments/{id}`, `DELETE /api/attachments/{id}` — copy-in lossless upload, SHA-256 verified download, soft delete.
  * `GET /api/export/markdown` — generates a clean Standup / Brag-Doc / Weekly Review Markdown summary for any date range.
  * `GET/PUT /api/sync/config`, `POST /api/sync/now` — configure BYOS provider, test connection, and trigger manual sync.
* **Background Scheduler (`backend/app/scheduler/`):**
  * Runs lightweight periodic checks while the daemon is active to flag overdue bills, bills due within 3 days, and upcoming high-priority work items, exposing a digest endpoint for UI notifications (and optional local desktop notification hook).

---

## 6. Stochastic Zone: Loose UI Structure & Creative Freedom Brief

*Instructions for the coding agent: Treat this section as an open design brief. Do NOT build a generic boilerplate SaaS admin template or raw spreadsheet UI. Invent a cohesive, distinctive, human-friendly visual language—choose your own palette, typography pairing, surface hierarchy, light/dark expression, layout rhythm, and subtle animations.*

### Experiential Principles
* **Calm & Tactile:** Feels like an inviting personal journal and command center you genuinely want to open daily.
* **Human Time & Urgency:** Surface time and money in natural language (`Due in 2 days`, `Overdue by 3 days`, `Paid last Tuesday`, `₹4,200 pending this month`) rather than sterile ISO strings.
* **Frictionless Logging:** Recording a paid bill, a new task, or already-finished work should take only a few seconds and feel quietly rewarding.

### Five Loose Spatial Territories (Arrange & Layer Freely)
Organize the app organically around these territories—combine, nest, or switch between them however feels clearest:

1. **The Omni-Bar (Always Reachable via `Ctrl/Cmd + K` or Floating Trigger):**
   * Unified natural-language capture + instant `FTS5` search.
   * As the user types, hit `POST /api/parse` to render live, editable visual hints (bucket, amount, due date, recurrence, tags) and support one-keystroke **"Log Done"** capture.
2. **The Pulse (Default Landing Territory):**
   * Answers three immediate questions at a glance: *What needs money soon? What job work needs focus today? What did I accomplish recently?*
3. **The Stream (Fluid Chronology):**
   * A continuous, human-readable timeline bridging upcoming commitments (bills, deadlines, plans) and past records (paid bills, completed work, attached receipts/proof-of-work).
4. **The Done Vault & Reflection:**
   * A dedicated archive of completed work and payment history with at least one expressive visual telemetry element (e.g., completion rhythm/heatmap or monthly paid-vs-pending visual) and a one-click Standup / Brag-Doc Markdown export.
5. **Vault Security, Sync Presence & Sharing Drawer:**
   * Quiet, trustworthy ambient status (`Synced`, `Encrypting...`, `Offline — queued`, `Locked`) plus clean flows for:
     * First-time setup (displaying the `LVK1-...` Master Key with copy and downloadable keyfile action),
     * Cold-loading a shared `.pvault` file + Master Key on a clean install,
     * Exporting `vault.pvault`, rotating the Master Key, and connecting Google Drive, OneDrive, AWS S3/R2, or a local folder.

### Hard Frontend Guardrails (Non-Negotiable)
* Responsive across both desktop monitors and mobile viewports.
* **Zero sensitive caching in browser storage:** Never write decrypted items, notes, attachments, the Master Key, or passphrases to `localStorage`, `sessionStorage`, or IndexedDB. Keep decrypted state strictly in memory and wipe it immediately when locked.
* Attachments must support drag-and-drop upload, inline preview (for images/PDFs where supported), and one-click download directly from the vault.
* Destructive actions (deleting an item or marking a bill paid) must feel clear, verifiable, and reflected cleanly in the ledger/history.

---

## 7. Phased Execution Plan & Mandatory Verification Gates

Execute strictly one milestone at a time. Write and run the automated test gate for each milestone and fix all failures before starting the next.

| Milestone | Scope | Mandatory Automated Verification Gate |
| :--- | :--- | :--- |
| **M1: Core DB, Attachments & Parser** | SQLite schema, `FTS5` triggers, CRUD repo, recurring bill rollover, copy-in lossless `attachment_blobs` with no-inflation guard, NL Quick-Capture parser. | `pytest` proves: CRUD + `FTS5` search; recurring bill rollover across month boundaries; **attaching PDF/PNG/text files, deleting the originals from disk, restarting, and recovering identical SHA-256 bytes**; compressible file shrinks (`zstd`) while incompressible random file does not bloat (`none`); 15+ NL parsing cases. |
| **M2: `.pvault` v2 Crypto & Master Key** | `PVLT\x00\x02` binary format, `LVK1-...` checksummed Master Key, HKDF wrapping, optional Argon2id passphrase slot, `zstd` whole-vault compression, `XChaCha20-Poly1305` + AAD, Cold-Load Import & Master Key rotation. | `pytest` proves: round-trip encrypt/decrypt; **flipping any 1 byte in header or ciphertext fails AEAD auth**; 1-char Master Key typo fails checksum cleanly; wrong valid-format key fails cleanly; **cold-loading `vault.pvault` + Master Key in an isolated empty directory restores 100% of items, payments, and attachment bytes**; Master Key rotation invalidates old key and unlocks with new key. |
| **M3: Auto-Sync & 2-Device Merge** | `LocalFolderProvider`, debouncer, `VACUUM INTO` snapshot, 5-snapshot local rollback ring, tombstone LWW merge for `items`/`attachments`, union merge for `payment_history`/`attachment_blobs`, `HTTP 412` conflict retry. | `pytest` simulates **2 independent offline devices concurrently** (Device A pays a recurring bill and attaches a receipt; Device B edits a work item, logs a win, and deletes a plan) and proves deterministic convergence with zero lost data, intact attachments on both devices, and successful `412` retry recovery. |
| **M4: Cloud BYOS Adapters & Keyring** | `S3Provider`, `GoogleDriveProvider`, `OneDriveProvider`, OS keyring credential storage, single-file conditional upload. | Mocked `moto` (S3) and `respx` (Drive/OneDrive) tests verify conditional `If-Match` / `IfNoneMatch` headers, `412` exception mapping, OAuth/IAM secret isolation in keyring, and zero external `.pblob` calls. |
| **M5: FastAPI Server & Scheduler** | All vault lifecycle, import/export, item, payment, attachment, parse, Markdown export, sync config, and scheduler routes; loopback-only default. | API tests verify `423 Locked` on all data routes before unlock and after lock; cold-load import endpoint; attachment streaming + `413` size guardrail; loopback host default. |
| **M6: Creative Frontend (Stochastic Zone)** | Complete React + TS + Vite UI covering all 5 territories, live NL parse pills, attachment preview/download, Master Key onboarding, Cold-Load Import UI, and BYOS sync setup. | `npm run build` succeeds with zero TypeScript errors; automated smoke test verifies create vault -> copy Master Key -> quick-capture bill & work -> attach file -> mark bill paid -> log done -> lock -> cold-load export. |

---

## 8. Agent Kickoff Rules

When beginning implementation:
1. Respect the Two-Zone boundary strictly: zero shortcuts in Sections 1–5; full aesthetic and UX creativity in Section 6.
2. Never commit `*.db`, `*.pvault`, keys, or test artifacts to Git—create `.gitignore` in M1.
3. Complete M1 -> M6 sequentially, reporting full `pytest` / build output at the end of every milestone before advancing.
