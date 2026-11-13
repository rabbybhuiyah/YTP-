"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { SeriesTable, TimeChart } from "@/components/TimeChart";
import type { Series, SoundReport } from "@/lib/api";
import { timeLabel } from "@/lib/format";
import { type LiveAudio, listen } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const KIND = { noisy: "Unusually noisy", loud: "Sudden loud sound", quiet: "Unusually quiet" } as const;

/** The camera's microphone: live loudness, listening, calls per hour and unusual noise. */
export function SoundPanel({ cameraId, timeZone, audio, liveAvailable }: {
  cameraId: string; timeZone: string; audio: LiveAudio | null | undefined; liveAvailable: boolean;
}) {
  const { from, to } = useMemo(() => {
    const to = new Date();
    return { from: new Date(to.getTime() - 24 * 3_600_000), to };
  }, []);
  const report = useApi<SoundReport>(`/cameras/${cameraId}/sound/report?from=${from.toISOString()}&to=${to.toISOString()}`, 60_000);
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const stopRef = useRef<(() => void) | null>(null);
  useEffect(() => () => stopRef.current?.(), []);

  const toggle = async () => {
    if (listening) { stopRef.current?.(); stopRef.current = null; setListening(false); return; }
    setError(null);
    try {
      stopRef.current = await listen(cameraId, (err) => { setListening(false); if (err) setError(err); });
      setListening(true);
    } catch (e) { setError((e as Error).message); }
  };

  const r = report.data;
  if (!r?.has_sound && !audio) {
    return (
      <div className="card" style={{ marginTop: 14 }}>
        <h2>Sound</h2>
        <p className="small muted" style={{ marginTop: 6 }}>
          {liveAvailable
            ? "No sound from this camera yet. Turn on the camera’s microphone/audio in its own app (for IMOU: device settings → audio), then restart the agent."
            : "Sound appears here while the agent runs on this computer."}
        </p>
      </div>
    );
  }
  const series: Series = { metric: "calls", granularity: "hour", points: (r?.hours ?? []).map((h) => ({ t: h.t, value: h.calls })) };
  // -70 dB (very quiet) to -10 dB (very loud) mapped onto the meter
  const pct = audio ? Math.max(0, Math.min(100, ((audio.level_db + 70) / 60) * 100)) : 0;

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h2>Sound</h2>
          <p className="small muted" style={{ marginTop: 2 }}>
            Calls are chirps or squawks: the sound jumping well above the background. One microphone cannot tell which bird made them.
          </p>
        </div>
        {audio && (
          <button aria-pressed={listening} onClick={toggle}>{listening ? "■ Stop listening" : "▶ Listen live"}</button>
        )}
      </div>
      {error && <p className="err" style={{ marginTop: 8 }}>{error}</p>}
      {audio && (
        <div className="row" style={{ gap: 14, margin: "12px 0", flexWrap: "nowrap" }}>
          <span className="small muted" style={{ width: 70 }}>Now</span>
          <div className="meter" role="meter" aria-valuemin={-70} aria-valuemax={-10} aria-valuenow={audio.level_db}
            aria-label="Sound level"><i style={{ width: `${pct}%`, background: audio.loud ? "var(--zone-queue)" : "var(--series-1)" }} /></div>
          <span className="small num" style={{ width: 150 }}>{audio.calls_minute} call{audio.calls_minute === 1 ? "" : "s"} this minute</span>
        </div>
      )}
      {r && r.has_sound && (
        <>
          <p className="small muted" style={{ margin: "6px 0 10px" }}>
            Last 24 hours: {r.calls.toLocaleString("en")} calls, loud for {r.loud_minutes} minutes in total
          </p>
          <TimeChart series={series} from={from} to={to} timeZone={timeZone} kind="bar" unit="calls" />
          <SeriesTable series={series} timeZone={timeZone} unit="calls" />
          <h2 style={{ marginTop: 14, fontSize: 14 }}>Unusual sound</h2>
          {r.baseline_days < 3 ? (
            <p className="small muted" style={{ marginTop: 4 }}>
              Learning what is normal: after about 3 days of sound ({r.baseline_days} so far) unusual noise and silence are flagged here.
            </p>
          ) : r.unusual.length === 0 ? (
            <p className="small muted" style={{ marginTop: 4 }}>Nothing unusual in the last 24 hours.</p>
          ) : (
            <ul className="zonelist" style={{ marginTop: 6 }}>
              {r.unusual.slice().reverse().map((e) => (
                <li key={e.start + e.kind}>
                  <span><b>{KIND[e.kind]}</b> <span className="small muted">{e.detail}</span></span>
                  <span className="small muted num">{timeLabel(e.start, timeZone, "minute", true)}–{timeLabel(e.end, timeZone, "minute")}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
