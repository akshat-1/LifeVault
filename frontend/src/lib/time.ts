import {
  differenceInCalendarDays,
  differenceInMinutes,
  format,
  isSameYear,
  isValid,
  parseISO,
} from "date-fns";

export const parse = (iso: string | null | undefined): Date | null => {
  if (!iso) return null;
  const d = parseISO(iso);
  return isValid(d) ? d : null;
};

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** "Due today", "Due in 3 days", "Overdue by 2 days", "Due Fri 18 Dec". */
export function dueLabel(iso: string | null, now = new Date()): string {
  const d = parse(iso);
  if (!d) return "No date";
  const days = differenceInCalendarDays(d, now);
  if (days < 0) return days === -1 ? "Overdue since yesterday" : `Overdue by ${plural(-days, "day")}`;
  if (days === 0) return "Due today";
  if (days === 1) return "Due tomorrow";
  if (days < 7) return `Due in ${plural(days, "day")}`;
  return `Due ${format(d, isSameYear(d, now) ? "EEE d MMM" : "d MMM yyyy")}`;
}

export type Urgency = "overdue" | "soon" | "later" | "none";
export function urgency(iso: string | null, now = new Date()): Urgency {
  const d = parse(iso);
  if (!d) return "none";
  const days = differenceInCalendarDays(d, now);
  if (days < 0) return "overdue";
  if (days <= 3) return "soon";
  return "later";
}

/** "just now", "12 min ago", "today 09:40", "yesterday", "last Tuesday", "3 Dec". */
export function agoLabel(iso: string | null, now = new Date()): string {
  const d = parse(iso);
  if (!d) return "";
  const mins = differenceInMinutes(now, d);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const days = differenceInCalendarDays(now, d);
  if (days === 0) return `today ${format(d, "HH:mm")}`;
  if (days === 1) return "yesterday";
  if (days < 7) return `last ${format(d, "EEEE")}`;
  return format(d, isSameYear(d, now) ? "d MMM" : "d MMM yyyy");
}

export function dayHeading(d: Date, now = new Date()): { primary: string; secondary: string } {
  const days = differenceInCalendarDays(d, now);
  const date = format(d, isSameYear(d, now) ? "EEE d MMM" : "EEE d MMM yyyy");
  const primary =
    days === 0 ? "Today" : days === 1 ? "Tomorrow" : days === -1 ? "Yesterday" : format(d, "EEEE");
  return { primary, secondary: date };
}

export function greeting(now = new Date()): string {
  const h = now.getHours();
  if (h < 5) return "Still up";
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  return "Good evening";
}

export const fullDate = (iso: string | null) => {
  const d = parse(iso);
  return d ? format(d, "EEE d MMM yyyy, HH:mm") : "";
};

export const toDateInput = (iso: string | null) => {
  const d = parse(iso);
  return d ? format(d, "yyyy-MM-dd") : "";
};

/** A date-only input means "by the end of that local day". */
export function fromDateInput(value: string): string | null {
  if (!value) return null;
  const [y, m, d] = value.split("-").map(Number);
  if (!y || !m || !d) return null;
  return new Date(y, m - 1, d, 23, 59, 59).toISOString();
}
