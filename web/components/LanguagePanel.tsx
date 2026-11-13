"use client";
import { useEffect, useRef, useState } from "react";
import {
  type AnswerSettings, type Language, type LiveCamera, type SoundType, agent, recordingUrl,
} from "@/lib/live";

const letter = (types: SoundType[], id: number | null) =>
  id === null ? "unknown" : types.find((t) => t.id === id)?.name ?? `Sound ${String.fromCharCode(65 + id)}`;

function hear(id: string) {
  void new Audio(recordingUrl(id, "wav")).play().catch(() => {});
}

/** The birds' vocabulary: kinds of sounds, recurring patterns, and talking back. */
export function LanguagePanel({ cameraId, live, canEdit }: { cameraId: string; live: LiveCamera | undefined; canEdit: boolean }) {
  const [lang, setLang] = useState<Language | null>(null);
  const [answer, setAnswer] = useState<AnswerSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const available = !!live?.language;
  const reload = () => setTick((t) => t + 1);

  useEffect(() => {
    if (!available) return;
    let current = true;
    const load = () => Promise.all([agent<Language>(`/language/${cameraId}`), agent<AnswerSettings>("/answer")])
      .then(([l, a]) => { if (current) { setLang(l); setAnswer(a); setNow(Date.now()); } })
      .catch((e) => { if (current) setError((e as Error).message); });
    void load();
    const id = setInterval(load, 15_000);
    return () => { current = false; clearInterval(id); };
  }, [available, cameraId, tick]);

  const run = async (fn: () => Promise<unknown>, done?: string) => {
    setError(null);
    setNote(null);
    try { await fn(); if (done) setNote(done); reload(); } catch (e) { setError((e as Error).message); }
  };
  const saveAnswer = (change: Partial<AnswerSettings>) => {
    if (!answer) return;
    const before = answer;
    const next = { ...answer, ...change };
    setAnswer(next); // show it at once
    void agent<AnswerSettings>("/answer", { method: "PUT", json: next })
      .then(setAnswer)
      .catch((e) => { setAnswer(before); setError((e as Error).message); });
  };
  const lastPattern = live?.language?.last_pattern;
  const recentPattern = lastPattern && now / 1000 - lastPattern.time < 60 ? lastPattern : null;
  const seenAt = useRef(0);
  useEffect(() => {
    if (!lastPattern || lastPattern.time === seenAt.current) return;
    seenAt.current = lastPattern.time;
    const t = setTimeout(() => setNow(Date.now()), 0);
    return () => clearTimeout(t);
  }, [lastPattern]);

  if (!available) {
    return (
      <div className="card" style={{ marginTop: 14 }}>
        <h2>Bird language</h2>
        <p className="small muted" style={{ marginTop: 6 }}>Works while the agent runs on this computer and the camera sends sound.</p>
      </div>
    );
  }
  const types = lang?.types ?? [];
  const learned = types.length > 0;

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div style={{ flex: 1, minWidth: 260 }}>
          <h2>Bird language</h2>
          <p className="small muted" style={{ marginTop: 2 }}>
            Every sound the birds make is recorded and sorted into kinds of sound by its shape: pitch, rise or fall, length,
            syllables and tone. This does not translate; it shows which sounds they use, when, and in what order, so you can
            work out what they may mean.
          </p>
        </div>
        {canEdit && (
          <div className="row">
            <button onClick={() => run(() => agent(`/cameras/${cameraId}/record-now`, { method: "POST", json: {} }), "Saved the last 10 seconds.")}>
              ● Record last 10 seconds
            </button>
            <button disabled={(lang?.recordings ?? 0) < (lang?.min_recordings ?? 15)}
              onClick={() => run(() => agent(`/language/${cameraId}/learn`, { method: "POST", json: {} }), "Sound types updated.")}>
              Learn now
            </button>
          </div>
        )}
      </div>
      {error && <p className="err" style={{ marginTop: 8 }}>{error}</p>}
      {note && <p className="small muted" style={{ marginTop: 8 }}>{note}</p>}
      {recentPattern && (
        <p className="notice" style={{ marginTop: 10 }}>
          <span className="live-dot" />Pattern heard just now: <b>{recentPattern.sequence.map((k) => letter(types, k)).join(" → ")}</b>
          {" "}(heard {recentPattern.count} times before)
        </p>
      )}
      {!learned && (
        <p className="small muted" style={{ marginTop: 10 }}>
          {lang ? `${lang.recordings} of ${lang.min_recordings} recordings needed before kinds of sound can be found. ` : ""}
          Recording happens by itself whenever the birds make a sound.
        </p>
      )}

      {learned && (
        <>
          <h2 style={{ marginTop: 14, fontSize: 14 }}>Their sounds ({types.length} kinds, from {lang!.learned_from} recordings)</h2>
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", marginTop: 8 }}>
            {types.map((t) => (
              <div key={t.id} className="card" style={{ padding: 12 }}>
                {/* eslint-disable-next-line @next/next/no-img-element -- generated by the local agent */}
                <img src={recordingUrl(t.example, "png")} alt={`Picture of ${t.name}: time across, pitch up`}
                  style={{ width: "100%", height: 80, objectFit: "fill", borderRadius: 6, display: "block" }} />
                <div className="row" style={{ justifyContent: "space-between", marginTop: 8 }}>
                  <b>{t.name}</b><span className="small muted num">{t.count}×</span>
                </div>
                {t.hints.length > 0 && (
                  <ul className="small muted" style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    {t.hints.map((h) => <li key={h}>{h}</li>)}
                  </ul>
                )}
                <div className="row" style={{ marginTop: 8, gap: 6 }}>
                  <button onClick={() => hear(t.example)} title="Hear it on this computer">▶ Hear</button>
                  <button onClick={() => run(() => agent(`/cameras/${cameraId}/play-recording`, { method: "POST", json: { recording: t.kept[0] ?? t.example } }),
                    `Saying ${t.name} to the birds.`)} title="Play it through the camera">🔊 Say it</button>
                  {canEdit && (
                    <button className="link small" onClick={() => {
                      const name = prompt("Name this sound (e.g. contact chirp, alarm)", t.name)?.trim();
                      if (name) void run(() => agent(`/language/${cameraId}/types/${t.id}`, { method: "PUT", json: { name } }));
                    }}>Rename</button>
                  )}
                </div>
                {canEdit && (
                  <label className="small" style={{ marginTop: 8 }}>
                    When they make this sound, reply with
                    <select value={t.reply} style={{ marginTop: 4 }}
                      onChange={(e) => run(() => agent(`/language/${cameraId}/types/${t.id}`, { method: "PUT", json: { reply: e.target.value } }))}>
                      <option value="same">the same sound</option>
                      {types.filter((o) => o.id !== t.id).map((o) => <option key={o.id} value={String(o.id)}>{o.name}</option>)}
                      <option value="none">nothing (don’t reply)</option>
                    </select>
                  </label>
                )}
              </div>
            ))}
          </div>

          <h2 style={{ marginTop: 16, fontSize: 14 }}>Patterns they repeat</h2>
          {lang!.patterns.length === 0 ? (
            <p className="small muted" style={{ marginTop: 4 }}>No sequence has come back {3} times yet.</p>
          ) : (
            <ul className="zonelist" style={{ marginTop: 6 }}>
              {lang!.patterns.map((p) => (
                <li key={p.sequence.join("-")}>
                  <span>
                    <b>{p.sequence.map((k) => letter(types, k)).join(" → ")}</b>
                    <span className="small muted"> · {p.hints.join(" · ")}</span>
                  </span>
                  <span className="small muted num">{p.count}×</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {answer && (
        <>
          <h2 style={{ marginTop: 16, fontSize: 14 }}>Talk back</h2>
          <p className="small muted" style={{ marginTop: 2 }}>
            When a bird makes a sound and then pauses, the camera answers with the reply chosen for that kind of sound.
            Playing their sounds back can excite or stress birds: start rarely and quietly, and watch how they react.
          </p>
          <div className="row" style={{ marginTop: 8, gap: 14 }}>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              <input type="checkbox" style={{ width: "auto" }} disabled={!canEdit || !learned} checked={answer.enabled}
                onChange={(e) => saveAnswer({ enabled: e.target.checked })} />
              Talk back
            </label>
            <label className="row small" style={{ margin: 0, gap: 6 }}>
              at most every
              <input type="number" min={0.5} max={1440} step={0.5} style={{ width: 70 }} disabled={!canEdit} value={answer.min_interval_min}
                onChange={(e) => saveAnswer({ min_interval_min: Number(e.target.value) || 2 })} />
              minutes, and
              <input type="number" min={1} max={60} style={{ width: 60 }} disabled={!canEdit} value={answer.max_per_hour}
                onChange={(e) => saveAnswer({ max_per_hour: Number(e.target.value) || 10 })} />
              times an hour
            </label>
          </div>
          {!learned && <p className="small muted" style={{ marginTop: 6 }}>Available once kinds of sound have been found.</p>}
          {live?.language?.last_answer && (
            <p className="small muted" style={{ marginTop: 6 }}>
              Last reply: heard {letter(types, live.language.last_answer.heard_type)}, answered with {letter(types, live.language.last_answer.reply_type)}
              {" "}({new Date(live.language.last_answer.time * 1000).toLocaleTimeString()})
            </p>
          )}
        </>
      )}

      {lang && lang.recent.length > 0 && (
        <details style={{ marginTop: 14 }}>
          <summary className="small muted" style={{ cursor: "pointer" }}>Recent recordings ({lang.recordings})</summary>
          <ul className="zonelist" style={{ marginTop: 6 }}>
            {lang.recent.map((r) => (
              <li key={r.id}>
                <span className="small">
                  <span className="num">{new Date(r.time * 1000).toLocaleTimeString()}</span>
                  {" · "}<b>{r.type === null ? "not sorted yet" : letter(types, r.type)}</b>
                  <span className="muted"> · {r.seconds}s{r.manual ? " · recorded by you" : ""}</span>
                </span>
                <span className="row" style={{ gap: 6 }}>
                  <button className="link small" onClick={() => hear(r.id)}>▶ Hear</button>
                  <button className="link small" onClick={() => run(() => agent(`/cameras/${cameraId}/play-recording`, { method: "POST", json: { recording: r.id } }), "Playing to the birds.")}>🔊 To birds</button>
                  {canEdit && <button className="link small" onClick={() => run(() => agent(`/recordings/${r.id}/keep`, { method: "POST", json: { kept: !r.kept } }))}>{r.kept ? "★ Kept" : "☆ Keep"}</button>}
                  {canEdit && <button className="link small danger" onClick={() => run(() => agent(`/recordings/${r.id}`, { method: "DELETE" }))}>Delete</button>}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
