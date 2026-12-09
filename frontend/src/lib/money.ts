const SYMBOL: Record<string, string> = { INR: "₹", USD: "$", EUR: "€" };

export function money(amount: number | null | undefined, currency = "INR", opts: { compact?: boolean } = {}): string {
  if (amount === null || amount === undefined) return "";
  const locale = currency === "INR" ? "en-IN" : "en-US";
  const fmt = new Intl.NumberFormat(locale, {
    maximumFractionDigits: Number.isInteger(amount) ? 0 : 2,
    minimumFractionDigits: Number.isInteger(amount) ? 0 : 2,
    notation: opts.compact && amount >= 100000 ? "compact" : "standard",
  });
  const sym = SYMBOL[currency];
  return sym ? `${sym}${fmt.format(amount)}` : `${fmt.format(amount)} ${currency}`;
}

export function sumByCurrency(rows: { amount: number | null; currency: string }[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const r of rows) if (r.amount) out.set(r.currency, (out.get(r.currency) ?? 0) + r.amount);
  return out;
}

export const formatBytes = (n: number) =>
  n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toFixed(1)} MB`;
