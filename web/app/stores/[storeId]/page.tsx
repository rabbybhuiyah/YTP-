"use client";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";
import { Shell } from "@/components/Shell";
import { SeriesTable, TimeChart } from "@/components/TimeChart";
import type { Camera, Series, Stat, Store, Summary } from "@/lib/api";
import { ago, count, duration } from "@/lib/format";
import { type LiveState, useLive } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const RANGES = [
  { key: "24h", label: "24 hours", hours: 24, granularity: "hour" },
  { key: "7d", label: "7 days", hours: 24 * 7, granularity: "day" },
  { key: "30d", label: "30 days", hours: 24 * 30, granularity: "day" },
] as const;
const REFRESH = 60_000;

function Tile({ label, stat, format, note, lowerIsBetter }: {
  label: string; stat: Stat | undefined; format: (v: number | null) => string; note: string; lowerIsBetter?: boolean;
}) {
  let delta = null;
  if (stat && stat.value !== null && stat.previous) {
    const pct = ((stat.value - stat.previous) / stat.previous) * 100;
    const good = lowerIsBetter ? pct <= 0 : pct >= 0;
    delta = (
      <span className={good ? "up" : "down"}>
        {pct >= 0 ? "▲" : "▼"} {Math.abs(pct).toFixed(0)}%
      </span>
    );
  }
  return (
    <div className="card tile">
      <div className="k">{label}</div>
      <div className="v num">{stat ? format(stat.value) : "–"}</div>
      <div className="d">{delta} {note}</div>
    </div>
  );
}

export default function Overview() {
  const { storeId } = useParams<{ storeId: string }>();
  const [rangeKey, setRangeKey] = useState<(typeof RANGES)[number]["key"]>("24h");
  const range = RANGES.find((r) => r.key === rangeKey)!;
  const store = useApi<Store>(`/stores/${storeId}`);
  const summary = useApi<Summary>(`/stores/${storeId}/summary`, REFRESH);
  const cameras = useApi<Camera[]>(`/stores/${storeId}/cameras`);
  const live = useLive();

  // The window only moves when the range changes or the summary refreshes.
  const { from, to } = useMemo(() => {
    const to = new Date();
    return { from: new Date(to.getTime() - range.hours * 3_600_000), to };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range.hours, summary.data?.as_of]);
  const q = (metric: string, extra = "") =>
    `/stores/${storeId}/timeseries?metric=${metric}&granularity=${range.granularity}` +
    `&from=${from.toISOString()}&to=${to.toISOString()}${extra}`;
  const visitors = useApi<Series>(q("in", "&kind=line"));
  const occupancy = useApi<Series>(q("occupancy_avg", "&kind=area"));
  const queue = useApi<Series>(q("occupancy_avg", "&kind=queue"));
  const wait = useApi<Series>(q("dwell_avg", "&kind=queue"));

  const tz = store.data?.timezone ?? "UTC";
  const s = summary.data;
  const chart = (title: string, sub: string, series: Series | null, kind: "bar" | "line", unit: string, format?: (v: number) => string) => (
    <div className="card">
      <h2>{title}</h2>
      <p className="small muted" style={{ marginBottom: 10 }}>{sub}</p>
      <TimeChart series={series} from={from} to={to} timeZone={tz} kind={kind} unit={unit} format={format} />
      <SeriesTable series={series} timeZone={tz} unit={unit} format={format} />
    </div>
  );
  const per = range.granularity === "hour" ? "hour" : "day";

  return (
    <Shell>
      <div className="head">
        <div>
          <h1>{store.data?.name ?? " "}</h1>
          <p className="small muted">
            {s ? (s.last_data_at ? `Last data ${ago(s.last_data_at)}` : "No data received yet") : " "} · times in {tz}
          </p>
        </div>
        <div className="seg" role="group" aria-label="Time range">
          {RANGES.map((r) => (
            <button key={r.key} aria-pressed={r.key === rangeKey} onClick={() => setRangeKey(r.key)}>{r.label}</button>
          ))}
        </div>
      </div>

      {summary.error && <p className="err">{summary.error}</p>}
      <LiveStrip live={live} cameraIds={cameras.data?.map((c) => c.id) ?? []} />
      <div className="grid tiles" style={{ marginBottom: 14 }}>
        <Tile label="Visitors today" stat={s?.visitors_today} format={(v) => count(v)} note="vs. this time yesterday" />
        <Tile label="In zones now" stat={s?.occupancy_now} format={(v) => count(v, 1)} note="people in measured areas" />
        <Tile label="Average dwell today" stat={s?.avg_dwell_seconds} format={duration} note="vs. yesterday" />
        <Tile label="Queue now" stat={s?.queue_length_now} format={(v) => count(v, 1)} note="people waiting" />
        <Tile label="Average wait today" stat={s?.avg_wait_seconds} format={duration} note="vs. yesterday" lowerIsBetter />
      </div>

      <div className="grid">
        {chart("Visitors", `People entering per ${per}, all counting lines`, visitors.data, "bar", "visitors")}
        <div className="grid two">
          {chart("People in measured areas", `Average per ${per}`, occupancy.data, "line", "people")}
          {chart("Queue length", `Average people waiting per ${per}`, queue.data, "line", "waiting")}
        </div>
        {chart("Checkout wait", `Average wait per ${per}`, wait.data, "line", "wait", (v) => duration(v))}
      </div>
    </Shell>
  );
}

/** Counts straight from the agent on this computer, several times a second. */
function LiveStrip({ live, cameraIds }: { live: LiveState | null; cameraIds: string[] }) {
  const cams = cameraIds.map((id) => live?.cameras[id]).filter((c) => c !== undefined);
  if (!live || cams.length === 0) return null;
  let people = 0, inZones = 0, queue = 0, entered = 0;
  for (const c of cams) {
    people += c.people;
    for (const z of Object.values(c.zones ?? {})) {
      if (z.kind === "line") entered += z.in_total;
      else if (z.kind === "queue") queue += z.now;
      else inZones += z.now;
    }
  }
  const item = (label: string, value: number) => (
    <div><div className="k small muted">{label}</div><div className="num" style={{ fontSize: 22, fontWeight: 650 }}>{value}</div></div>
  );
  return (
    <div className="card" style={{ marginBottom: 14, display: "flex", gap: 28, alignItems: "center", flexWrap: "wrap" }}>
      <div className="row small" style={{ fontWeight: 600 }}><span className="live-dot" />Live</div>
      {item("In view", people)}
      {item("In zones", inZones)}
      {item("Queue", queue)}
      {item("Entered since start", entered)}
      <span className="small muted" style={{ marginLeft: "auto" }}>From the agent on this computer; charts below update each minute.</span>
    </div>
  );
}
