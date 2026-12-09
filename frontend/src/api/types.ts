export type Bucket = "bill" | "work" | "plan" | "win";
export type Status = "pending" | "in_progress" | "waiting" | "done";
export type Priority = "low" | "medium" | "high";
export type Recurrence = "none" | "weekly" | "monthly" | "quarterly" | "yearly";
export type Direction = "payable" | "receivable";

export interface Link {
  label: string;
  url: string;
}

export interface Item {
  id: string;
  bucket: Bucket;
  title: string;
  notes: string;
  status: Status;
  priority: Priority;
  tags: string[];
  links: Link[];
  due_date: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
  amount: number | null;
  currency: string;
  direction: Direction | null;
  counterparty: string | null;
  recurrence: Recurrence;
  device_id: string;
  hlc_ts: string;
}

export interface Attachment {
  id: string;
  item_id: string;
  file_name: string;
  mime_type: string;
  raw_sha256: string;
  added_at: string;
  deleted_at: string | null;
  raw_size_bytes: number;
  stored_size_bytes: number;
  compression: "zstd" | "none";
}

export interface Payment {
  id: string;
  item_id: string;
  amount: number;
  currency: string;
  paid_at: string;
  method: string | null;
  note: string;
  device_id: string;
}

export interface ItemDetail extends Item {
  attachments: Attachment[];
  payments: Payment[];
}

export interface ParseSpan {
  start: number;
  end: number;
  kind: "status" | "tag" | "amount" | "recurrence" | "due_date" | "counterparty";
  value: unknown;
  text: string;
}

export interface ParseResult {
  title: string;
  bucket: Bucket;
  bucket_source: "tag" | "done_prefix" | "inferred" | "default";
  status: Status;
  tags: string[];
  amount: number | null;
  currency: string;
  direction: Direction | null;
  counterparty: string | null;
  due_date: string | null;
  recurrence: Recurrence;
  completed_at: string | null;
  spans: ParseSpan[];
}

export type SyncState =
  | "not_configured"
  | "locked"
  | "synced"
  | "dirty"
  | "syncing"
  | "encrypting"
  | "offline_queued"
  | "conflict_warning"
  | "error";

export interface VaultStatus {
  initialized: boolean;
  locked: boolean;
  vault_id: string | null;
  rev: number | null;
  has_passphrase_slot: boolean;
  size_bytes: number | null;
  size_warning: boolean;
  idle_lock_minutes: number;
  sync: {
    status: SyncState;
    provider_id: string | null;
    last_synced_at: string | null;
    pending_changes?: boolean;
    error: string | null;
  };
}

export interface Digest {
  generated_at: string;
  overdue_bills: Item[];
  bills_due_soon: Item[];
  focus_work: Item[];
  recent_wins: Item[];
  owed_to_me: Item[];
  pending_this_month: { currency: string; amount: number; display: string }[];
  counts: { overdue: number; due_soon: number; focus: number };
}

export interface MonthlyTotal {
  month: string;
  currency: string;
  total: number;
  payments: number;
}

export type ProviderId = "local_folder" | "s3" | "gdrive" | "onedrive";

export interface SyncConfig {
  provider_id: ProviderId | null;
  config: Record<string, string>;
  has_secret: boolean;
  remote_path: string;
  last_synced_at: string | null;
  rev: number;
  status: SyncState;
  error: string | null;
}

export interface SyncRunResult {
  status: SyncState;
  pulled: boolean;
  pushed: boolean;
  attempts: number;
  rev: number | null;
  message: string | null;
}

export interface SaveState {
  locked: boolean;
  initialized: boolean;
  unsaved_local_changes: boolean;
  sync: {
    configured: boolean;
    provider_id: string | null;
    pending_changes: boolean;
    status: SyncState;
    last_synced_at: string | null;
    error: string | null;
  };
}

export interface QuitResult {
  stopping: true;
  saved_locally: true;
  synced: boolean | null;
}
