"use client";
import { useEffect, useRef } from "react";
import type { Heatmap } from "@/lib/api";

// One hue, light to dark (sequential): more footfall is darker and more opaque.
const STOPS: [number, number, number][] = [[205, 226, 251], [42, 120, 214], [13, 54, 107]];

function colour(f: number): string {
  const seg = f < 0.5 ? 0 : 1;
  const k = f < 0.5 ? f * 2 : (f - 0.5) * 2;
  const [a, b] = [STOPS[seg], STOPS[seg + 1]];
  const c = a.map((v, i) => Math.round(v + (b[i] - v) * k));
  return `rgba(${c[0]},${c[1]},${c[2]},${0.25 + 0.6 * f})`;
}

export function HeatmapLayer({ data }: { data: Heatmap }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d")!;
    ctx.clearRect(0, 0, data.cols, data.rows);
    if (data.max === 0) return;
    for (let r = 0; r < data.rows; r++) {
      for (let c = 0; c < data.cols; c++) {
        const v = data.grid[r][c];
        if (v === 0) continue;
        // square root so quiet areas stay visible next to one busy spot
        ctx.fillStyle = colour(Math.sqrt(v / data.max));
        ctx.fillRect(c, r, 1, 1);
      }
    }
  }, [data]);
  return <canvas ref={ref} width={data.cols} height={data.rows} style={{ filter: "blur(6px)", pointerEvents: "none" }} aria-label="Footfall heatmap" />;
}
