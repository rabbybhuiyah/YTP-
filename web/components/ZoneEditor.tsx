"use client";
import { useEffect, useRef, useState } from "react";
import { api, frameUrl, type Camera, type Heatmap, type Pt, type VisionObject, type Zone, type ZoneKind } from "@/lib/api";
import { HeatmapLayer } from "./HeatmapLayer";
import type { LiveTrack, LiveZone } from "@/lib/live";

const KIND: Record<ZoneKind, { label: string; colour: string; help: string }> = {
  line: { label: "Counting line", colour: "var(--zone-line)", help: "Click two points across a doorway. The arrow shows which way counts as “in”." },
  area: { label: "Area", colour: "var(--zone-area)", help: "Click around a display or aisle to measure how many people are there and how long they stay." },
  queue: { label: "Queue", colour: "var(--zone-queue)", help: "Click around where people wait to pay. Only people who stay a few seconds count." },
};
const clamp = (v: number) => Math.min(1, Math.max(0, v));

export function ZoneEditor({
  camera, zones, canEdit, heatmap, objects = [], liveSrc = null, liveZones, onLiveError, onChanged,
  kinds = ["line", "area", "queue"], areaHelp, liveTracks, pickedTrack = null, onPickTrack,
}: {
  camera: Camera; zones: Zone[]; canEdit: boolean; heatmap: Heatmap | null; objects?: VisionObject[];
  liveSrc?: string | null; liveZones?: Record<string, LiveZone>; onLiveError?: () => void; onChanged: () => void;
  kinds?: ZoneKind[]; areaHelp?: string; liveTracks?: LiveTrack[]; pickedTrack?: number | null; onPickTrack?: (t: LiveTrack) => void;
}) {
  const stage = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 450 });
  const [tool, setTool] = useState<ZoneKind | null>(null);
  const [draft, setDraft] = useState<Pt[]>([]);
  const [name, setName] = useState("");
  const [drag, setDrag] = useState<{ zone: string; index: number } | null>(null);
  // A dragged zone's unsaved shape. It is tied to the `zones` array it was made
  // from, so it disappears by itself once the saved zones are reloaded.
  const [moved, setMoved] = useState<{ base: Zone[]; zone: string; points: Pt[] } | null>(null);
  const local = moved && moved.base === zones
    ? zones.map((z) => (z.id === moved.zone ? { ...z, points: moved.points } : z))
    : zones;
  const [error, setError] = useState<string | null>(null);
  // Keyed by the still's timestamp, so a new still clears an earlier load error.
  const [failedFrame, setFailedFrame] = useState<string | null>(null);
  const frameOk = camera.has_reference_frame && failedFrame !== camera.reference_frame_at;

  useEffect(() => {
    if (!stage.current) return;
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(stage.current);
    return () => ro.disconnect();
  }, []);

  const px = (p: Pt) => [p[0] * size.w, p[1] * size.h] as const;
  const at = (e: React.PointerEvent): Pt => {
    const r = stage.current!.getBoundingClientRect();
    return [clamp((e.clientX - r.left) / r.width), clamp((e.clientY - r.top) / r.height)];
  };
  const run = async (fn: () => Promise<unknown>) => {
    try { setError(null); await fn(); onChanged(); } catch (e) { setError((e as Error).message); }
  };

  const draftDone = tool === "line" ? draft.length === 2 : draft.length >= 3;
  const cancel = () => { setTool(null); setDraft([]); setName(""); };
  const save = () => run(async () => {
    await api(`/cameras/${camera.id}/zones`, {
      method: "POST",
      body: { kind: tool, name: name.trim() || KIND[tool!].label, points: draft, settings: {} },
    });
    cancel();
  });
  const patch = (z: Zone, points: Pt[]) =>
    run(() => api(`/zones/${z.id}`, { method: "PATCH", body: { kind: z.kind, name: z.name, points, settings: z.settings } }));

  const onDown = (e: React.PointerEvent) => {
    if (!tool || !canEdit) return;
    if (tool === "line" && draft.length >= 2) return;
    setDraft([...draft, at(e)]);
  };
  const onMove = (e: React.PointerEvent) => {
    if (!drag) return;
    const p = at(e);
    const z = local.find((z) => z.id === drag.zone);
    if (z) setMoved({ base: zones, zone: z.id, points: z.points.map((q, i) => (i === drag.index ? p : q)) });
  };
  const onUp = () => {
    if (!drag) return;
    const z = local.find((z) => z.id === drag.zone);
    setDrag(null);
    if (z && moved) patch(z, z.points);
  };

  const shape = (kind: ZoneKind, points: Pt[], key: string, label?: string, zoneId?: string) => {
    const c = KIND[kind].colour;
    const P = points.map(px);
    if (P.length === 0) return null;
    const mid = [P.reduce((s, p) => s + p[0], 0) / P.length, P.reduce((s, p) => s + p[1], 0) / P.length];
    let arrow = null;
    if (kind === "line" && P.length === 2) {
      // "in" is the right-hand side when walking from the first point to the second
      const [dx, dy] = [P[1][0] - P[0][0], P[1][1] - P[0][1]];
      const len = Math.hypot(dx, dy) || 1;
      const [nx, ny] = [-dy / len, dx / len];
      const tip = [mid[0] + nx * 34, mid[1] + ny * 34];
      arrow = (
        <g stroke={c} strokeWidth={3} fill="none" strokeLinecap="round">
          <line x1={mid[0]} y1={mid[1]} x2={tip[0]} y2={tip[1]} />
          <polyline points={`${tip[0] - nx * 10 + ny * 7},${tip[1] - ny * 10 - nx * 7} ${tip[0]},${tip[1]} ${tip[0] - nx * 10 - ny * 7},${tip[1] - ny * 10 + nx * 7}`} />
        </g>
      );
    }
    return (
      <g key={key}>
        {kind === "line" || P.length < 3
          ? <polyline points={P.map((p) => p.join(",")).join(" ")} stroke={c} strokeWidth={3} fill="none" strokeLinecap="round" />
          : <polygon points={P.map((p) => p.join(",")).join(" ")} stroke={c} strokeWidth={2.5} fill={c} fillOpacity={0.18} strokeLinejoin="round" />}
        {arrow}
        {label && (
          <text x={kind === "line" ? (P[0][0] > size.w / 2 ? P[0][0] - 12 : P[0][0] + 12) : mid[0]}
            y={kind === "line" ? P[0][1] - 12 : mid[1]}
            textAnchor={kind === "line" ? (P[0][0] > size.w / 2 ? "end" : "start") : "middle"} fontSize={13} fontWeight={600}
            fill="#fff" stroke="rgba(0,0,0,0.75)" strokeWidth={3} paintOrder="stroke">{label}</text>
        )}
        {P.map((p, i) => (
          <circle
            key={i} cx={p[0]} cy={p[1]} r={7} fill="#fff" stroke={c} strokeWidth={3}
            style={{ cursor: zoneId && canEdit && !tool ? "grab" : "default" }}
            onPointerDown={zoneId && canEdit && !tool ? (e) => { e.stopPropagation(); (e.target as Element).setPointerCapture(e.pointerId); setDrag({ zone: zoneId, index: i }); } : undefined}
          />
        ))}
      </g>
    );
  };

  return (
    <div className="editor">
      <div className="card" style={{ padding: 10 }}>
        <div className="stage" ref={stage} onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp}
          style={{ cursor: tool ? "crosshair" : "default" }}>
          {liveSrc
            // eslint-disable-next-line @next/next/no-img-element -- MJPEG stream from the local agent
            ? <img src={liveSrc} alt={`Live view from ${camera.name}`} draggable={false} onError={onLiveError} />
            : frameOk
            // eslint-disable-next-line @next/next/no-img-element -- authenticated API image, not a static asset
            ? <img src={frameUrl(camera.id, camera.reference_frame_at)} alt={`View from ${camera.name}`} draggable={false} onError={() => setFailedFrame(camera.reference_frame_at)} />
            : <div className="placeholder">No camera image yet. It appears here the first time this store’s edge device connects. You can still draw zones now.</div>}
          {heatmap && <HeatmapLayer data={heatmap} />}
          {objects.map((o, i) => (
            <div key={i} className="vision-box" style={{
              left: `${o.box[0] * 100}%`, top: `${o.box[1] * 100}%`,
              width: `${(o.box[2] - o.box[0]) * 100}%`, height: `${(o.box[3] - o.box[1]) * 100}%`,
            }}><span>{o.name} {Math.round(o.score * 100)}%</span></div>
          ))}
          <svg>
            {local.map((z) => shape(z.kind, z.points, z.id, z.name, z.id))}
            {tool && shape(tool, draft, "draft")}
          </svg>
          {liveSrc && liveTracks && onPickTrack && !tool && liveTracks.map((t) => (
            <button
              key={t.id}
              className={`track-pick${pickedTrack === t.id ? " on" : ""}`}
              style={{
                left: `${t.box[0] * 100}%`, top: `${t.box[1] * 100}%`,
                width: `${(t.box[2] - t.box[0]) * 100}%`, height: `${(t.box[3] - t.box[1]) * 100}%`,
              }}
              title={t.name ? `${t.name}: click to update or rename` : "Click to name this bird"}
              aria-label={t.name ? `Bird ${t.name}` : `Unnamed bird ${t.id}`}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={() => onPickTrack(t)}
            />
          ))}
        </div>
      </div>

      <div className="card">
        {!tool && (
          <>
            <h2>Zones</h2>
            {local.length === 0 && <p className="small muted" style={{ marginTop: 6 }}>Nothing is measured until you draw a zone.</p>}
            <ul className="zonelist" style={{ margin: "8px 0 14px" }}>
              {local.map((z) => (
                <li key={z.id}>
                  <span><span className="swatch" style={{ background: KIND[z.kind].colour }} />{z.name}
                    <span className="small muted"> · {KIND[z.kind].label.toLowerCase()}</span>
                    {liveZones?.[z.id] && <LiveBadge zone={liveZones[z.id]} />}</span>
                  {canEdit && (
                    <span className="row" style={{ gap: 8 }}>
                      {z.kind === "line" && <button className="link small" onClick={() => patch(z, [z.points[1], z.points[0]])}>Flip</button>}
                      <button className="link small danger" onClick={() => { if (confirm(`Delete “${z.name}” and its history?`)) run(() => api(`/zones/${z.id}`, { method: "DELETE" })); }}>Delete</button>
                    </span>
                  )}
                </li>
              ))}
            </ul>
            {canEdit ? (
              <>
                <label>Add a zone</label>
                <div className="row">
                  {kinds.map((k) => (
                    <button key={k} onClick={() => { setTool(k); setDraft([]); }}>
                      <span className="swatch" style={{ background: KIND[k].colour }} />{KIND[k].label}
                    </button>
                  ))}
                </div>
                <p className="small muted" style={{ marginTop: 10 }}>Drag a zone’s corners to adjust it.</p>
              </>
            ) : <p className="small muted">Your role can view zones but not change them.</p>}
          </>
        )}
        {tool && (
          <>
            <h2>New {KIND[tool].label.toLowerCase()}</h2>
            <p className="small muted" style={{ margin: "6px 0 12px" }}>{tool === "area" && areaHelp ? areaHelp : KIND[tool].help}</p>
            <div className="field">
              <label htmlFor="zone-name">Name</label>
              <input id="zone-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={tool === "line" ? "Main entrance" : tool === "queue" ? "Checkout" : "Promo display"} />
            </div>
            <div className="row">
              <button className="primary" disabled={!draftDone} onClick={save}>Save zone</button>
              <button onClick={() => setDraft(draft.slice(0, -1))} disabled={draft.length === 0}>Undo point</button>
              <button onClick={cancel}>Cancel</button>
            </div>
            <p className="small muted" style={{ marginTop: 10 }}>
              {draft.length} point{draft.length === 1 ? "" : "s"} placed{!draftDone && ` · needs ${tool === "line" ? 2 : 3}`}
            </p>
          </>
        )}
        {error && <p className="err" style={{ marginTop: 10 }}>{error}</p>}
      </div>
    </div>
  );
}

function LiveBadge({ zone }: { zone: LiveZone }) {
  const text = zone.kind === "line"
    ? `${zone.in_total} in · ${zone.out_total} out`
    : `${zone.now} ${zone.kind === "queue" ? "waiting" : "here"} now`;
  return <span className="live-badge num" title="Live, since the agent started">{text}</span>;
}
