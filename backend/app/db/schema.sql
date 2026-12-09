-- LifeVault schema v1 (PLAN.md §2A, verbatim tables + indexes + FTS triggers).
-- NOTE: the vault DB lives in memory only (deserialize/serialize); WAL does not apply.

-- 1. Unified items across all 4 life buckets
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    bucket TEXT NOT NULL CHECK (bucket IN ('bill', 'work', 'plan', 'win')),
    title TEXT NOT NULL,
    notes TEXT DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'waiting', 'done')),
    priority TEXT DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high')),
    tags TEXT NOT NULL DEFAULT '[]',
    links TEXT NOT NULL DEFAULT '[]',

    due_date TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,

    amount REAL,
    currency TEXT DEFAULT 'INR',
    direction TEXT CHECK (direction IN ('payable', 'receivable')),
    counterparty TEXT,
    recurrence TEXT DEFAULT 'none' CHECK (recurrence IN ('none', 'weekly', 'monthly', 'quarterly', 'yearly')),

    device_id TEXT NOT NULL,
    hlc_ts TEXT NOT NULL
);

-- 2. Immutable append-only payment & IOU ledger
CREATE TABLE payment_history (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    paid_at TEXT NOT NULL,
    method TEXT,
    note TEXT DEFAULT '',
    device_id TEXT NOT NULL
);

-- 3. Copy-in, content-addressed, losslessly compressed attachment storage
CREATE TABLE attachment_blobs (
    raw_sha256 TEXT PRIMARY KEY,
    raw_size_bytes INTEGER NOT NULL,
    stored_size_bytes INTEGER NOT NULL,
    compression TEXT NOT NULL CHECK (compression IN ('zstd', 'none')),
    data BLOB NOT NULL,
    created_at TEXT NOT NULL
);

-- 4. Attachment metadata linked to items
CREATE TABLE attachments (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL REFERENCES attachment_blobs(raw_sha256),
    added_at TEXT NOT NULL,
    deleted_at TEXT,
    device_id TEXT NOT NULL
);

-- 5. Local sync state (per-device; stripped from uploaded snapshots)
CREATE TABLE sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    vault_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    provider_id TEXT,
    remote_path TEXT DEFAULT 'vault.pvault',
    last_synced_etag TEXT,
    last_synced_at TEXT,
    last_rev INTEGER NOT NULL DEFAULT 0,
    is_dirty INTEGER NOT NULL DEFAULT 0
);

-- 6. Full-text search (external content). Tombstoned rows stay indexed and are
--    filtered out by joining on items.deleted_at. items has no INTEGER PRIMARY KEY, so
--    VACUUM may renumber rowids: always run 'rebuild' after VACUUM (db.connection.vacuum).
CREATE VIRTUAL TABLE items_fts USING fts5(
    title, notes, tags, counterparty,
    content='items', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER items_ai AFTER INSERT ON items BEGIN
    INSERT INTO items_fts(rowid, title, notes, tags, counterparty)
    VALUES (new.rowid, new.title, new.notes, new.tags, new.counterparty);
END;

CREATE TRIGGER items_ad AFTER DELETE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, title, notes, tags, counterparty)
    VALUES ('delete', old.rowid, old.title, old.notes, old.tags, old.counterparty);
END;

CREATE TRIGGER items_au AFTER UPDATE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, title, notes, tags, counterparty)
    VALUES ('delete', old.rowid, old.title, old.notes, old.tags, old.counterparty);
    INSERT INTO items_fts(rowid, title, notes, tags, counterparty)
    VALUES (new.rowid, new.title, new.notes, new.tags, new.counterparty);
END;

CREATE INDEX idx_items_bucket_status_due ON items(bucket, status, due_date);
CREATE INDEX idx_items_deleted ON items(deleted_at);
CREATE INDEX idx_payments_item_paid ON payment_history(item_id, paid_at);
CREATE INDEX idx_attachments_item ON attachments(item_id);
CREATE INDEX idx_attachments_sha ON attachments(raw_sha256);
