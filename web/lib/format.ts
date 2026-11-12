export function duration(seconds: number | null): string {
  if (seconds === null) return "–";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return s ? `${m}m ${s}s` : `${m}m`;
}

export function count(v: number | null, digits = 0): string {
  if (v === null) return "–";
  return v.toLocaleString("en", { maximumFractionDigits: digits });
}

export function timeLabel(iso: string, timeZone: string, granularity: "minute" | "hour" | "day", long = false): string {
  const d = new Date(iso);
  if (granularity === "day") {
    return d.toLocaleDateString("en", { timeZone, weekday: "short", day: "numeric", month: long ? "short" : undefined });
  }
  const time = d.toLocaleTimeString("en", { timeZone, hour: "2-digit", minute: "2-digit", hour12: false });
  return long ? `${d.toLocaleDateString("en", { timeZone, weekday: "short", day: "numeric", month: "short" })}, ${time}` : time;
}

export function ago(iso: string | null): string {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
