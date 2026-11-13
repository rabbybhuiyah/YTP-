"use client";
import { useEffect, useRef, useState } from "react";
import { type AutoResponse, type LiveCamera, type Sound, agent } from "@/lib/live";

/** The camera's speaker: hold to talk, saved sounds, and the automatic response. */
export function SpeakerPanel({ cameraId, live, canEdit, birdsMode }: {
  cameraId: string; live: LiveCamera | undefined; canEdit: boolean; birdsMode: boolean;
}) {
  const [sounds, setSounds] = useState<Sound[] | null>(null);
  const [auto, setAuto] = useState<AutoResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [recording, setRecording] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const available = !!live?.speaker;

  const [tick, setTick] = useState(0);
  const load = async () => setTick((t) => t + 1);
  useEffect(() => {
    if (!available) return;
    let current = true;
    Promise.all([agent<{ sounds: Sound[] }>("/sounds"), agent<AutoResponse>("/auto-response")])
      .then(([s, a]) => { if (current) { setSounds(s.sounds); setAuto(a); } })
      .catch((e) => { if (current) setError((e as Error).message); });
    return () => { current = false; };
  }, [available, tick]);

  const run = async (fn: () => Promise<unknown>, done?: string) => {
    setError(null);
    setNote(null);
    try { await fn(); if (done) setNote(done); } catch (e) { setError((e as Error).message); }
  };

  const startTalk = async () => {
    setError(null);
    setNote(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      const parts: Blob[] = [];
      rec.ondataavailable = (e) => parts.push(e.data);
      rec.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(parts, { type: rec.mimeType });
        if (blob.size < 2000) { setNote("Hold the button while you speak."); return; }
        void run(() => agent(`/cameras/${cameraId}/talk`, { method: "POST", body: blob }), "Sent to the camera.");
      };
      rec.start();
      recorder.current = rec;
      setRecording(true);
    } catch {
      setError("This browser could not use your microphone. Allow microphone access for this page.");
    }
  };
  const stopTalk = () => {
    if (recorder.current && recorder.current.state !== "inactive") recorder.current.stop();
    recorder.current = null;
    setRecording(false);
  };

  const saveAuto = (change: Partial<AutoResponse>) => {
    if (!auto) return;
    const next = { ...auto, ...change };
    void run(async () => setAuto(await agent<AutoResponse>("/auto-response", { method: "PUT", json: next })));
  };

  if (!available) {
    return (
      <div className="card" style={{ marginTop: 14 }}>
        <h2>Speaker</h2>
        <p className="small muted" style={{ marginTop: 6 }}>Talking and sounds work while the agent runs on this computer.</p>
      </div>
    );
  }
  const event = live?.speaker?.last_event;

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h2>Speaker {live?.speaker?.speaking && <span className="live-badge">playing…</span>}</h2>
          <p className="small muted" style={{ marginTop: 2 }}>Sound plays through the camera. Keep it gentle: birds startle easily.</p>
        </div>
        {canEdit && (
          <button className={recording ? "primary" : ""} aria-pressed={recording}
            onPointerDown={startTalk} onPointerUp={stopTalk} onPointerLeave={() => recording && stopTalk()}
            onKeyDown={(e) => { if ((e.key === " " || e.key === "Enter") && !recording) { e.preventDefault(); void startTalk(); } }}
            onKeyUp={(e) => { if (e.key === " " || e.key === "Enter") stopTalk(); }}>
            {recording ? "● Recording… release to send" : "🎙 Hold to talk"}
          </button>
        )}
      </div>
      {error && <p className="err" style={{ marginTop: 8 }}>{error}</p>}
      {note && <p className="small muted" style={{ marginTop: 8 }}>{note}</p>}
      {event && event.kind === "speaker_error" && <p className="err" style={{ marginTop: 8 }}>Speaker: {event.detail}</p>}

      <h2 style={{ marginTop: 14, fontSize: 14 }}>Your sounds</h2>
      {sounds?.length === 0 && <p className="small muted" style={{ marginTop: 4 }}>No sounds yet. Add a recording such as calm music or a whistle.</p>}
      <ul className="zonelist" style={{ marginTop: 6 }}>
        {sounds?.map((s) => (
          <li key={s.id}>
            <span>{s.name} <span className="small muted num">{s.seconds}s</span></span>
            <span className="row" style={{ gap: 8 }}>
              <button onClick={() => run(() => agent(`/cameras/${cameraId}/play`, { method: "POST", json: { sound: s.id } }), `Playing ${s.name}.`)}>▶ Play</button>
              {canEdit && <button className="link small danger" onClick={() => {
                if (confirm(`Delete ${s.name}?`)) void run(async () => { await agent(`/sounds/${s.id}`, { method: "DELETE" }); await load(); });
              }}>Delete</button>}
            </span>
          </li>
        ))}
      </ul>
      {canEdit && (
        <div className="row" style={{ marginTop: 10 }}>
          <input ref={fileInput} type="file" accept="audio/*,video/*" style={{ display: "none" }} onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) void run(async () => {
              await agent(`/sounds?name=${encodeURIComponent(file.name.replace(/\.[^.]+$/, ""))}`, { method: "POST", body: file });
              await load();
            }, `Added ${file.name}.`);
          }} />
          <button onClick={() => fileInput.current?.click()}>Add a sound file…</button>
          <span className="small muted">MP3, WAV, M4A and most others, up to 2 minutes.</span>
        </div>
      )}

      {birdsMode && auto && (
        <>
          <h2 style={{ marginTop: 16, fontSize: 14 }}>Automatic response</h2>
          <p className="small muted" style={{ marginTop: 2 }}>Play a sound by itself when the birds panic or fight.</p>
          <div className="row" style={{ marginTop: 8, gap: 14 }}>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              <input type="checkbox" style={{ width: "auto" }} disabled={!canEdit || !sounds?.length}
                checked={auto.enabled} onChange={(e) => saveAuto({ enabled: e.target.checked, sound_id: auto.sound_id ?? sounds?.[0]?.id ?? null })} />
              On
            </label>
            <select aria-label="Sound to play" style={{ width: "auto" }} disabled={!canEdit || !sounds?.length}
              value={auto.sound_id ?? ""} onChange={(e) => saveAuto({ sound_id: e.target.value || null })}>
              <option value="">Choose a sound</option>
              {sounds?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              <input type="checkbox" style={{ width: "auto" }} disabled={!canEdit} checked={auto.on_panic}
                onChange={(e) => saveAuto({ on_panic: e.target.checked })} />when they panic
            </label>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              <input type="checkbox" style={{ width: "auto" }} disabled={!canEdit} checked={auto.on_fight}
                onChange={(e) => saveAuto({ on_fight: e.target.checked })} />when two fight
            </label>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              at most every
              <input type="number" min={1} max={1440} style={{ width: 70 }} disabled={!canEdit} value={auto.min_interval_min}
                onChange={(e) => saveAuto({ min_interval_min: Number(e.target.value) || 10 })} />
              minutes
            </label>
          </div>
          {event && event.kind !== "speaker_error" && (
            <p className="small muted" style={{ marginTop: 8 }}>
              Last event: {event.kind === "panic" ? "panic" : "fight"} — {event.detail} ({new Date(event.time * 1000).toLocaleTimeString()})
            </p>
          )}
        </>
      )}
    </div>
  );
}
