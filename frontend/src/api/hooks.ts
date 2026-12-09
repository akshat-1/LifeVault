import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, qs, request } from "./client";
import type {
  Attachment,
  Digest,
  Item,
  ItemDetail,
  MonthlyTotal,
  ParseResult,
  Payment,
  SyncConfig,
  SyncRunResult,
  VaultStatus,
} from "./types";

export const keys = {
  status: ["vault-status"] as const,
  items: (filter: object) => ["items", filter] as const,
  item: (id: string) => ["item", id] as const,
  digest: ["digest"] as const,
  payments: ["payments"] as const,
  sync: ["sync-config"] as const,
};

export function useVaultStatus(enabled = true) {
  return useQuery({
    queryKey: keys.status,
    queryFn: ({ signal }) => api.get<VaultStatus>("/api/vault/status", signal),
    refetchInterval: 5000,
    enabled,
  });
}

export interface ItemFilter {
  bucket?: string;
  status?: string;
  q?: string;
  tag?: string;
  include_deleted?: boolean;
  limit?: number;
}

export function useItems(filter: ItemFilter, enabled = true) {
  return useQuery({
    queryKey: keys.items(filter),
    queryFn: ({ signal }) => api.get<Item[]>(`/api/items${qs({ ...filter })}`, signal),
    enabled,
    placeholderData: (prev) => prev,
  });
}

export function useItem(id: string | null) {
  return useQuery({
    queryKey: keys.item(id ?? ""),
    queryFn: ({ signal }) => api.get<ItemDetail>(`/api/items/${id}`, signal),
    enabled: Boolean(id),
  });
}

export function useDigest() {
  return useQuery({
    queryKey: keys.digest,
    queryFn: ({ signal }) => api.get<Digest>("/api/digest", signal),
    refetchInterval: 60_000,
  });
}

export function usePayments() {
  return useQuery({
    queryKey: keys.payments,
    queryFn: ({ signal }) =>
      api.get<{ payments: Payment[]; monthly_totals: MonthlyTotal[] }>("/api/payments", signal),
  });
}

export function useSyncConfig(enabled = true) {
  return useQuery({
    queryKey: keys.sync,
    queryFn: ({ signal }) => api.get<SyncConfig>("/api/sync/config", signal),
    enabled,
  });
}

/** Invalidate everything data-related after any write. */
export function useRefreshData() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "vault-status" });
    void qc.invalidateQueries({ queryKey: keys.status });
  };
}

export function useCreateItem() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post<Item>("/api/items", body),
    onSuccess: refresh,
  });
}

export function usePatchItem() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: Record<string, unknown> }) =>
      api.patch<Item>(`/api/items/${id}`, patch),
    onSuccess: refresh,
  });
}

export function useDeleteItem() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: (id: string) => api.del<Item>(`/api/items/${id}`),
    onSuccess: refresh,
  });
}

export function useRestoreItem() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: (id: string) => api.post<Item>(`/api/items/${id}/restore`),
    onSuccess: refresh,
  });
}

export function usePay() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: Record<string, unknown> }) =>
      api.post<{ payment: Payment; item: Item }>(`/api/items/${id}/pay`, body),
    onSuccess: refresh,
  });
}

export function useUpload() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: ({ itemId, file }: { itemId: string; file: File }) =>
      request<Attachment>(`/api/items/${itemId}/attachments`, {
        method: "POST",
        body: file,
        headers: {
          "X-File-Name": encodeURIComponent(file.name),
          "Content-Type": file.type || "application/octet-stream",
        },
      }),
    onSuccess: refresh,
  });
}

export function useDeleteAttachment() {
  const refresh = useRefreshData();
  return useMutation({
    mutationFn: (id: string) => api.del<void>(`/api/attachments/${id}`),
    onSuccess: refresh,
  });
}

export async function parseText(text: string, signal?: AbortSignal): Promise<ParseResult> {
  return request<ParseResult>("/api/parse", { method: "POST", json: { text }, signal });
}

export async function syncNow(): Promise<SyncRunResult> {
  return api.post<SyncRunResult>("/api/sync/now");
}
