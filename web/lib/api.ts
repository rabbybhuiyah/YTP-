export type Me = { user_id: string; email: string; org_id: string; org_name: string; role: string };
export type Store = { id: string; name: string; timezone: string };
export type Camera = { id: string; store_id: string; name: string; has_stream_url: boolean; has_reference_frame: boolean; reference_frame_at: string | null; subject: "people" | "birds"; rotation: 0 | 90 | 180 | 270 };
export type ZoneKind = "line" | "area" | "queue";
export type Pt = [number, number];
export type Zone = { id: string; camera_id: string; kind: ZoneKind; name: string; points: Pt[]; settings: Record<string, unknown> };
export type Device = { id: string; store_id: string; name: string; last_seen_at: string | null; token?: string };
export type Stat = { value: number | null; previous: number | null };
export type Summary = {
  as_of: string; visitors_today: Stat; occupancy_now: Stat; avg_dwell_seconds: Stat;
  queue_length_now: Stat; avg_wait_seconds: Stat; last_data_at: string | null;
};
export type SeriesPoint = { t: string; value: number | null };
export type Series = { metric: string; granularity: "minute" | "hour" | "day"; points: SeriesPoint[] };
export type VisionObject = { name: string; score: number; box: [number, number, number, number] };
export type Vision = {
  configured: boolean; enabled: boolean; interval_minutes: number;
  latest: { analysed_at: string; labels: { name: string; score: number }[]; objects: VisionObject[]; error: string | null } | null;
};
export type Bird = { id: string; camera_id: string; name: string; colour: string };
export type BirdStats = {
  bird: Bird; seen_minutes: number; active_pct: number; rest_pct: number;
  bursts_per_hour: number; chases_per_hour: number; chased_per_hour: number; distance_per_hour: number;
  naughty_score: number; calm_score: number; zones: Record<string, number>;
  hours: { t: string; active_pct: number; bursts: number }[];
};
export type BirdReport = {
  start: string; end: string; birds: BirdStats[]; most_naughty: string | null; most_calm: string | null; min_minutes: number;
};
export type SoundReport = {
  start: string; end: string; has_sound: boolean; calls: number; loud_minutes: number; baseline_days: number;
  hours: { t: string; calls: number; level_avg_db: number; level_peak_db: number }[];
  unusual: { start: string; end: string; kind: "noisy" | "loud" | "quiet"; detail: string }[];
};
export type Heatmap = { rows: number; cols: number; grid: number[][]; max: number };

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function detail(body: unknown, fallback: string): string {
  const d = (body as { detail?: unknown } | null)?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return fallback;
}

export async function api<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method: init?.method ?? "GET",
    headers: init?.body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
    credentials: "same-origin",
  });
  if (res.status === 401 && !path.startsWith("/auth/") && typeof window !== "undefined") {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/login"); // full reload on purpose: drops all client state
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(res.status, detail(body, `Request failed (${res.status})`));
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

// The version in the query string makes the browser fetch a new still when one arrives.
export const frameUrl = (cameraId: string, version?: string | null) =>
  `/api/cameras/${cameraId}/reference-frame${version ? `?v=${encodeURIComponent(version)}` : ""}`;
