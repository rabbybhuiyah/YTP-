"use client";
import { useEffect, useRef, useState } from "react";
import type { Series } from "@/lib/api";
import { timeLabel } from "@/lib/format";

const STEP_MS = { minute: 60_000, hour: 3_600_000, day: 86_400_000 };
const H = 220;
const M = { top: 12, right: 12, bottom: 24, left: 38 };

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (v <= m * pow) return m * pow;
  return 10 * pow;
}

/** One series over time. Bars for counts per period, a line for levels. */
export function TimeChart({
  series, from, to, timeZone, kind, unit, format = (v) => v.toLocaleString("en", { maximumFractionDigits: 1 }),
}: {
  series: Series | null; from: Date; to: Date; timeZone: string; kind: "bar" | "line";
  unit: string; format?: (v: number) => string;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(600);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([e]) => setW(e.contentRect.width));
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  const pts = (series?.points ?? []).filter((p) => p.value !== null) as { t: string; value: number }[];
  if (!series || pts.length === 0) {
    // keep the measured wrapper mounted so the width is known before data arrives
    return <div className="chart" ref={wrap}><div className="empty">{series ? "No data in this period" : "Loading…"}</div></div>;
  }

  const step = STEP_MS[series.granularity];
  const t0 = Math.min(from.getTime(), new Date(pts[0].t).getTime());
  const t1 = Math.max(to.getTime(), new Date(pts[pts.length - 1].t).getTime() + step);
  const iw = Math.max(50, w - M.left - M.right);
  const ih = H - M.top - M.bottom;
  const max = niceMax(Math.max(...pts.map((p) => p.value)));
  const x = (ms: number) => M.left + ((ms - t0) / (t1 - t0)) * iw;
  const y = (v: number) => M.top + ih - (v / max) * ih;
  const slot = (step / (t1 - t0)) * iw;
  const barW = Math.max(1, Math.min(slot - 2, 28));
  const cx = (p: { t: string }) => x(new Date(p.t).getTime() + (kind === "bar" ? step / 2 : 0));

  const everyNth = Math.max(1, Math.ceil(pts.length / Math.max(2, Math.floor(iw / 64))));
  const active = hover !== null ? pts[hover] : null;

  const onMove = (e: React.PointerEvent) => {
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
    let best = 0;
    for (let i = 1; i < pts.length; i++) if (Math.abs(cx(pts[i]) - px) < Math.abs(cx(pts[best]) - px)) best = i;
    setHover(best);
  };

  return (
    <div className="chart" ref={wrap}>
      <svg height={H} role="img" aria-label={`${unit} over time`} onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
        {[0, 0.5, 1].map((f) => (
          <g key={f}>
            <line className="gridline" x1={M.left} x2={M.left + iw} y1={y(max * f)} y2={y(max * f)} />
            <text className="tick num" x={M.left - 8} y={y(max * f) + 4} textAnchor="end">{format(max * f)}</text>
          </g>
        ))}
        {pts.map((p, i) => i % everyNth === 0 && (
          <text key={p.t} className="tick num" x={cx(p)} y={H - 6} textAnchor="middle">
            {timeLabel(p.t, timeZone, series.granularity)}
          </text>
        ))}
        {kind === "bar" && pts.map((p, i) => {
          const h = Math.max(0, y(0) - y(p.value));
          const r = Math.min(4, barW / 2, h);
          const bx = cx(p) - barW / 2;
          return (
            <path
              key={p.t}
              d={`M${bx},${y(0)}V${y(0) - h + r}Q${bx},${y(0) - h} ${bx + r},${y(0) - h}H${bx + barW - r}Q${bx + barW},${y(0) - h} ${bx + barW},${y(0) - h + r}V${y(0)}Z`}
              fill="var(--series-1)"
              opacity={hover === null || hover === i ? 1 : 0.45}
            />
          );
        })}
        {kind === "line" && (
          <>
            <path
              // a gap in the data (store closed, device offline) breaks the line rather than bridging it
              d={pts.map((p, i) => {
                const gap = i > 0 && new Date(p.t).getTime() - new Date(pts[i - 1].t).getTime() > step * 1.5;
                return `${i && !gap ? "L" : "M"}${cx(p)},${y(p.value)}`;
              }).join("")}
              fill="none" stroke="var(--series-1)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round"
            />
            {active && (
              <>
                <line className="gridline" x1={cx(active)} x2={cx(active)} y1={M.top} y2={M.top + ih} />
                <circle cx={cx(active)} cy={y(active.value)} r={5} fill="var(--series-1)" stroke="var(--surface)" strokeWidth={2} />
              </>
            )}
          </>
        )}
      </svg>
      {active && (
        <div className="tip" style={{ left: cx(active), top: y(active.value) - 8 }}>
          <b>{format(active.value)}</b> {unit} · {timeLabel(active.t, timeZone, series.granularity, true)}
        </div>
      )}
    </div>
  );
}

/** The same numbers as a table, for screen readers and for copying. */
export function SeriesTable({ series, timeZone, unit, format }: {
  series: Series | null; timeZone: string; unit: string; format?: (v: number) => string;
}) {
  if (!series || series.points.length === 0) return null;
  return (
    <details className="small" style={{ marginTop: 8 }}>
      <summary className="muted" style={{ cursor: "pointer" }}>Show as table</summary>
      <div style={{ maxHeight: 220, overflow: "auto", marginTop: 6 }}>
        <table>
          <thead><tr><th>Time</th><th style={{ textAlign: "right" }}>{unit}</th></tr></thead>
          <tbody>
            {series.points.map((p) => (
              <tr key={p.t}>
                <td>{timeLabel(p.t, timeZone, series.granularity, true)}</td>
                <td className="num" style={{ textAlign: "right" }}>
                  {p.value === null ? "–" : format ? format(p.value) : p.value.toLocaleString("en")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
