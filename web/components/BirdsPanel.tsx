"use client";
import { useMemo, useState } from "react";
import { SeriesTable, TimeChart } from "@/components/TimeChart";
import { api, type Bird, type BirdReport, type BirdStats, type Series } from "@/lib/api";
import { duration } from "@/lib/format";
import type { LiveCamera, LiveTrack } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const PERIODS = [
  { key: "today", label: "Today" },
  { key: "7d", label: "7 days" },
  { key: "30d", label: "30 days" },
] as const;

function range(key: (typeof PERIODS)[number]["key"], timeZone: string): { from: Date; to: Date } {
  const to = new Date();
  if (key === "today") {
    // midnight in the store's timezone
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" })
      .formatToParts(to).reduce<Record<string, number>>((a, p) => (p.type === "literal" ? a : { ...a, [p.type]: Number(p.value) }), {});
    return { from: new Date(to.getTime() - ((parts.hour * 60 + parts.minute) * 60 + parts.second) * 1000), to };
  }
  return { from: new Date(to.getTime() - (key === "7d" ? 7 : 30) * 86_400_000), to };
}

/** Naming birds from the live view, and who is the most naughty / the calmest. */
export function BirdsPanel({ cameraId, timeZone, canEdit, live, picked, onClearPick }: {
  cameraId: string; timeZone: string; canEdit: boolean; live: LiveCamera | undefined;
  picked: LiveTrack | null; onClearPick: () => void;
}) {
  const birds = useApi<Bird[]>(`/cameras/${cameraId}/birds`);
  const [period, setPeriod] = useState<(typeof PERIODS)[number]["key"]>("today");
  const { from, to } = useMemo(() => range(period, timeZone), [period, timeZone]);
  const report = useApi<BirdReport>(
    `/cameras/${cameraId}/birds/report?from=${from.toISOString()}&to=${to.toISOString()}`, 60_000);
  const [selected, setSelected] = useState<string | null>(null);
  const reload = () => { birds.reload(); report.reload(); };

  return (
    <>
      {picked && canEdit && (
        <NameBird cameraId={cameraId} track={picked} birds={birds.data ?? []} onDone={() => { onClearPick(); reload(); }} />
      )}
      <div className="card" style={{ marginTop: 14 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Your birds</h2>
            <p className="small muted" style={{ marginTop: 2 }}>
              {live ? "Click a bird on the live video to name it. " : "Turn on Live to name birds. "}
              Each bird is recognised by its colours. Draw areas such as Perch, Food, Water or Floor to see where each one spends its time.
            </p>
          </div>
          <div className="seg" role="group" aria-label="Period">
            {PERIODS.map((p) => (
              <button key={p.key} aria-pressed={p.key === period} onClick={() => setPeriod(p.key)}>{p.label}</button>
            ))}
          </div>
        </div>
        {live?.intruders && Object.keys(live.intruders).length > 0 && (
          <p className="err" style={{ marginTop: 10 }}>
            Near the cage now: {Object.entries(live.intruders).map(([k, n]) => `${n} ${k}${n > 1 ? "s" : ""}`).join(", ")}
          </p>
        )}
        {birds.data?.length === 0 && <p className="empty">No birds named yet.</p>}
        {report.data && report.data.birds.length > 0 && (
          <>
            <Awards report={report.data} />
            <BirdTable report={report.data} live={live} canEdit={canEdit} selected={selected}
              onSelect={setSelected} onChanged={reload} />
          </>
        )}
      </div>
      {selected && report.data && (
        <BirdDetail stats={report.data.birds.find((b) => b.bird.id === selected) ?? null}
          from={from} to={to} timeZone={timeZone} period={period} />
      )}
    </>
  );
}

function Awards({ report }: { report: BirdReport }) {
  const find = (id: string | null) => report.birds.find((b) => b.bird.id === id);
  const naughty = find(report.most_naughty);
  const calm = find(report.most_calm);
  if (!naughty && !calm) {
    return <p className="small muted" style={{ margin: "12px 0" }}>Rankings appear once a bird has been seen for {report.min_minutes} minutes in this period.</p>;
  }
  const card = (title: string, b: BirdStats | undefined, why: string) => b && (
    <div className="card award" style={{ flex: 1, minWidth: 240 }}>
      <span className="swatch" style={{ background: b.bird.colour }} aria-hidden />
      <div>
        <div className="small muted">{title}</div>
        <div style={{ fontSize: 20, fontWeight: 650 }}>{b.bird.name}</div>
        <div className="small muted">{why}</div>
      </div>
    </div>
  );
  return (
    <div className="row" style={{ gap: 12, margin: "14px 0", alignItems: "stretch" }}>
      {card("Most naughty", naughty, naughty
        ? `${naughty.bursts_per_hour} bursts and ${naughty.chases_per_hour} chases an hour, active ${naughty.active_pct}% of the time` : "")}
      {card("Calmest", calm, calm ? `resting ${calm.rest_pct}% of the time` : "")}
    </div>
  );
}

function BirdTable({ report, live, canEdit, selected, onSelect, onChanged }: {
  report: BirdReport; live: LiveCamera | undefined; canEdit: boolean; selected: string | null;
  onSelect: (id: string | null) => void; onChanged: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const run = async (fn: () => Promise<unknown>) => {
    try { setError(null); await fn(); onChanged(); } catch (e) { setError((e as Error).message); }
  };
  return (
    <div style={{ overflowX: "auto" }}>
      <table>
        <thead>
          <tr>
            <th>Bird</th><th>Now</th><th>Naughty</th><th style={{ textAlign: "right" }}>Active</th>
            <th style={{ textAlign: "right" }}>Bursts/h</th><th style={{ textAlign: "right" }}>Chases/h</th>
            <th>Favourite place</th><th />
          </tr>
        </thead>
        <tbody>
          {report.birds.map((s) => {
            const lb = live?.birds?.[s.bird.id];
            const ranked = s.seen_minutes >= report.min_minutes;
            const fav = Object.entries(s.zones)[0];
            return (
              <tr key={s.bird.id} style={{ background: selected === s.bird.id ? "var(--surface-2)" : undefined }}>
                <td>
                  <button className="link" style={{ color: "var(--text)", fontWeight: 600 }}
                    onClick={() => onSelect(selected === s.bird.id ? null : s.bird.id)}>
                    <span className="swatch" style={{ background: s.bird.colour, borderRadius: "50%" }} />{s.bird.name}
                  </button>
                  <div className="small muted">seen {duration(s.seen_minutes * 60)}</div>
                </td>
                <td className="small">{!live ? "–" : !lb?.in_view ? <span className="muted">not in view</span>
                  : lb.active ? "moving" : "resting"}</td>
                <td>
                  {ranked ? (
                    <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
                      <div className="bar" style={{ width: 80 }}><i style={{ width: `${s.naughty_score}%` }} /></div>
                      <span className="num small">{Math.round(s.naughty_score)}</span>
                    </div>
                  ) : <span className="small muted">not enough data</span>}
                </td>
                <td className="num" style={{ textAlign: "right" }}>{s.active_pct}%</td>
                <td className="num" style={{ textAlign: "right" }}>{s.bursts_per_hour}</td>
                <td className="num" style={{ textAlign: "right" }}>{s.chases_per_hour}</td>
                <td className="small">{fav ? `${fav[0]} (${fav[1]}%)` : <span className="muted">–</span>}</td>
                <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                  {canEdit && (
                    <>
                      <button className="link small" onClick={() => {
                        const name = prompt(`New name for ${s.bird.name}`, s.bird.name)?.trim();
                        if (name && name !== s.bird.name) run(() => api(`/birds/${s.bird.id}`, { method: "PATCH", body: { name } }));
                      }}>Rename</button>{" "}
                      <button className="link small danger" onClick={() => {
                        if (confirm(`Forget ${s.bird.name} and its history?`)) run(() => api(`/birds/${s.bird.id}`, { method: "DELETE" }));
                      }}>Delete</button>
                    </>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {error && <p className="err" style={{ marginTop: 8 }}>{error}</p>}
      <p className="small muted" style={{ marginTop: 8 }}>
        Naughty compares the birds with each other: bursts of darting or flapping, chasing other birds (counts double) and time spent active.
      </p>
    </div>
  );
}

function BirdDetail({ stats, from, to, timeZone, period }: {
  stats: BirdStats | null; from: Date; to: Date; timeZone: string; period: string;
}) {
  if (!stats) return null;
  const series: Series = { metric: "active_pct", granularity: period === "today" ? "hour" : "hour",
    points: stats.hours.map((h) => ({ t: h.t, value: h.active_pct })) };
  return (
    <div className="card" style={{ marginTop: 14 }}>
      <h2><span className="swatch" style={{ background: stats.bird.colour, borderRadius: "50%" }} />{stats.bird.name}: activity by hour</h2>
      <p className="small muted" style={{ marginBottom: 10 }}>
        Share of each hour spent moving · {stats.distance_per_hour} body lengths an hour · chased by others {stats.chased_per_hour} times an hour
      </p>
      <TimeChart series={series} from={from} to={to} timeZone={timeZone} kind="bar" unit="% active" format={(v) => `${Math.round(v)}%`} />
      <SeriesTable series={series} timeZone={timeZone} unit="% active" format={(v) => `${Math.round(v)}%`} />
      {Object.keys(stats.zones).length > 0 && (
        <div style={{ marginTop: 12 }}>
          <div className="small muted" style={{ marginBottom: 6 }}>Where it spends its time</div>
          {Object.entries(stats.zones).map(([name, pct]) => (
            <div key={name} className="row small" style={{ gap: 8, marginBottom: 4, flexWrap: "nowrap" }}>
              <span style={{ width: 110 }}>{name}</span>
              <div className="bar" style={{ flex: 1, maxWidth: 260 }}><i style={{ width: `${Math.min(100, pct)}%` }} /></div>
              <span className="num">{pct}%</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function NameBird({ cameraId, track, birds, onDone }: {
  cameraId: string; track: LiveTrack; birds: Bird[]; onDone: () => void;
}) {
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const profile = track.profile;
  const run = async (fn: () => Promise<unknown>) => {
    try { setError(null); await fn(); onDone(); } catch (e) { setError((e as Error).message); }
  };
  const normalised = profile ? (() => { const s = profile.reduce((a, b) => a + b, 0) || 1; return profile.map((v) => v / s); })() : null;
  return (
    <div className="card" style={{ marginTop: 14, borderColor: "#f5c542" }}>
      <h2>{track.name ? `This is ${track.name}` : "Name this bird"}</h2>
      {!normalised ? (
        <p className="small muted" style={{ marginTop: 6 }}>Not enough of this bird is visible to learn its colours. Try when it is in clear view.</p>
      ) : (
        <>
          {!track.name && (
            <form className="row" style={{ marginTop: 10 }} onSubmit={(e) => {
              e.preventDefault();
              run(() => api(`/cameras/${cameraId}/birds`, { method: "POST", body: { name: name.trim(), profile: normalised } }));
            }}>
              <input aria-label="Bird name" required autoFocus value={name} onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Mango" style={{ maxWidth: 220 }} />
              <button className="primary">Save</button>
            </form>
          )}
          {birds.length > 0 && (
            <div className="row small" style={{ marginTop: 10, gap: 6 }}>
              <span className="muted">{track.name ? "Wrong bird? It is actually:" : "Or it is one you already named:"}</span>
              {birds.filter((b) => b.id !== track.bird_id).map((b) => (
                <button key={b.id} onClick={() => run(() => api(`/birds/${b.id}`, { method: "PATCH", body: { profile: normalised } }))}>
                  <span className="swatch" style={{ background: b.colour, borderRadius: "50%" }} />{b.name}
                </button>
              ))}
              {track.bird_id && (
                <button onClick={() => run(() => api(`/birds/${track.bird_id}`, { method: "PATCH", body: { profile: normalised } }))}>
                  Update {track.name}’s colours from this view
                </button>
              )}
            </div>
          )}
          <p className="small muted" style={{ marginTop: 8 }}>The agent picks up changes within a minute.</p>
        </>
      )}
      {error && <p className="err" style={{ marginTop: 8 }}>{error}</p>}
      <button className="link small" style={{ marginTop: 8 }} onClick={onDone}>Close</button>
    </div>
  );
}
