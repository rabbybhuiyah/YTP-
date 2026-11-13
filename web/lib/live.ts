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
  audio?: LiveAudio | null;
  speaker?: { speaking: boolean; last_event: { kind: string; detail: string; time: number } | null } | null;
  follow?: FollowState | null;
  language?: {
    last_pattern: { sequence: number[]; count: number; time: number } | null;
    last_answer: { heard_type: number | null; reply_type: number | null; call: string; time: number } | null;
  } | null;
};
export type SoundType = { id: number; name: string; reply: string; count: number; example: string; hints: string[]; kept: string[] };
export type Pattern = { sequence: number[]; count: number; last: number; hints: string[] };
export type Recording = { id: string; time: number; seconds: number; peak_db: number; kept: boolean; manual: boolean; type: number | null };
export type Language = {
  types: SoundType[]; patterns: Pattern[]; recordings: number; min_recordings: number;
  learned_at: number | null; learned_from: number; recent: Recording[];
};
export type AnswerSettings = { enabled: boolean; delay_s: number; min_interval_min: number; max_per_hour: number };
export const recordingUrl = (id: string, kind: "wav" | "png") => `${LIVE_URL}/recordings/${id}.${kind}`;
export type FollowState = {
  enabled: boolean; target: string | null; reverse: boolean;
  moving: boolean; paused: boolean; method: string | null; error: string | null;
};
export type LiveAudio = { level_db: number; floor_db: number | null; loud: boolean; calls_minute: number; calls_total: number };
export type Sound = { id: string; name: string; seconds: number };
export type AutoResponse = { enabled: boolean; sound_id: string | null; on_panic: boolean; on_fight: boolean; min_interval_min: number };

/** Calls the agent on this computer (speaker, sounds). */
export async function agent<T>(path: string, init?: { method?: string; body?: BodyInit; json?: unknown }): Promise<T> {
  const res = await fetch(`${LIVE_URL}${path}`, {
    method: init?.method ?? "GET",
    body: init?.json !== undefined ? JSON.stringify(init.json) : init?.body,
    headers: init?.json !== undefined ? { "Content-Type": "application/json" } : undefined,
  }).catch(() => { throw new Error("The agent on this computer is not reachable"); });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail ?? `Request failed (${res.status})`);
  return data as T;
}

/** Plays the camera's live sound. Returns a function that stops it. */
export async function listen(cameraId: string, onEnd: (error?: string) => void): Promise<() => void> {
  const ctx = new AudioContext();
  const abort = new AbortController();
  const res = await fetch(`${LIVE_URL}/cameras/${cameraId}/audio.pcm`, { signal: abort.signal });
  if (!res.ok || !res.body) {
    await ctx.close();
    throw new Error(res.status === 404 ? "No sound from this camera" : `Could not listen (${res.status})`);
  }
  const rate = Number(res.headers.get("X-Sample-Rate") ?? 16000);
  const reader = res.body.getReader();
  let playAt = 0;
  let carry: Uint8Array | null = null;
  (async () => {
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        let bytes = value;
        if (carry) { const b = new Uint8Array(carry.length + bytes.length); b.set(carry); b.set(bytes, carry.length); bytes = b; carry = null; }
        if (bytes.length % 2) { carry = bytes.slice(-1); bytes = bytes.slice(0, -1); }
        const samples = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2);
        if (!samples.length) continue;
        const buffer = ctx.createBuffer(1, samples.length, rate);
        const ch = buffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) ch[i] = samples[i] / 32768;
        const src = ctx.createBufferSource();
        src.buffer = buffer;
        src.connect(ctx.destination);
        // keep about a quarter second of sound queued; if we fall behind, skip ahead
        if (playAt < ctx.currentTime + 0.05 || playAt > ctx.currentTime + 1.0) playAt = ctx.currentTime + 0.25;
        src.start(playAt);
        playAt += buffer.duration;
      }
      onEnd();
    } catch (e) {
      if (!abort.signal.aborted) onEnd((e as Error).message);
    }
  })();
  return () => { abort.abort(); void ctx.close(); };
}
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
