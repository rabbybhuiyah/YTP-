"use client";
import { useEffect, useState } from "react";

/** The agent's live view. It runs on the same computer as the browser (see edge/agent/live.py). */
export const LIVE_URL = process.env.NEXT_PUBLIC_LIVE_URL ?? "http://localhost:8001";

export type LiveZone =
  | { kind: "line"; name: string; in_minute: number; out_minute: number; in_total: number; out_total: number }
  | { kind: "area" | "queue"; name: string; now: number };
export type LiveTrack = { id: number; box: [number, number, number, number]; bird_id: string | null; name: string | null; profile: number[] | null };
export type LiveBird = { name: string; in_view: boolean; active: boolean; speed: number; seen_s: number; active_s: number; bursts: number; chases: number; chased: number };
export type LiveCamera = {
  name: string; people: number; detect_fps: number; updated: number; zones?: Record<string, LiveZone>;
  // bird mode
  birds?: Record<string, LiveBird>; tracks?: LiveTrack[]; intruders?: Record<string, number>;
};
export type LiveState = { time: number; cameras: Record<string, LiveCamera> };

export const liveVideoUrl = (cameraId: string) => `${LIVE_URL}/cameras/${cameraId}/live.mjpg`;

/** Live counts pushed by the agent several times a second; null while it is unreachable. */
export function useLive(): LiveState | null {
  const [state, setState] = useState<LiveState | null>(null);
  useEffect(() => {
    const source = new EventSource(`${LIVE_URL}/events`);
    source.onmessage = (e) => {
      try { setState(JSON.parse(e.data)); } catch { /* ignore a malformed message */ }
    };
    source.onerror = () => setState(null); // EventSource keeps retrying by itself
    return () => source.close();
  }, []);
  return state;
}
