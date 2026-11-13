"use client";
import { useState } from "react";
import { api, type Vision } from "@/lib/api";
import { ago } from "@/lib/format";

/** Google Cloud Vision scene description for one camera. */
export function VisionPanel({ cameraId, vision, canEdit, showObjects, onShowObjects, onChanged }: {
  cameraId: string; vision: Vision | null; canEdit: boolean;
  showObjects: boolean; onShowObjects: (v: boolean) => void; onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!vision) return null;

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try { await fn(); onChanged(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const latest = vision.latest;

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h2>Scene description</h2>
          <p className="small muted" style={{ marginTop: 2 }}>
            Google Cloud Vision labels what this camera sees. It analyses the blurred still, at most every{" "}
            {vision.interval_minutes} minutes, and only while switched on. The still is sent to Google.
          </p>
        </div>
        {vision.configured && canEdit && (
          <div className="row">
            <label className="row small" style={{ margin: 0, gap: 6, cursor: "pointer" }}>
              <input type="checkbox" style={{ width: "auto" }} checked={vision.enabled} disabled={busy}
                onChange={(e) => run(() => api(`/cameras/${cameraId}/vision`, { method: "PUT", body: { enabled: e.target.checked } }))} />
              On
            </label>
            <button disabled={busy || !vision.enabled}
              onClick={() => run(() => api(`/cameras/${cameraId}/vision/analyse`, { method: "POST" }))}>
              {busy ? "Analysing…" : "Analyse now"}
            </button>
          </div>
        )}
      </div>

      {!vision.configured && (
        <p className="notice" style={{ marginTop: 10 }}>
          Not set up: the server has no Google Cloud Vision API key. On Windows, run the start script once with
          {" "}<code>-SetGoogleVisionKey</code>; see the README.
        </p>
      )}
      {error && <p className="err" style={{ marginTop: 10 }}>{error}</p>}
      {latest?.error && (
        <p className="err" style={{ marginTop: 10 }}>Google Vision returned an error {ago(latest.analysed_at)}: {latest.error}</p>
      )}
      {latest && !latest.error && (
        <>
          <p className="small muted" style={{ margin: "10px 0 8px" }}>Analysed {ago(latest.analysed_at)}</p>
          <div className="row" style={{ gap: 6 }}>
            {latest.labels.length === 0 && <span className="small muted">No labels returned.</span>}
            {latest.labels.map((l) => (
              <span key={l.name} className="chip">{l.name} <span className="muted num">{Math.round(l.score * 100)}%</span></span>
            ))}
          </div>
          {latest.objects.length > 0 && (
            <label className="row small" style={{ margin: "10px 0 0", gap: 6, cursor: "pointer" }}>
              <input type="checkbox" style={{ width: "auto" }} checked={showObjects} onChange={(e) => onShowObjects(e.target.checked)} />
              Show {latest.objects.length} object{latest.objects.length === 1 ? "" : "s"} on the image
            </label>
          )}
        </>
      )}
      {vision.configured && vision.enabled && !latest && (
        <p className="small muted" style={{ marginTop: 10 }}>Waiting for the next still from the camera, or press Analyse now.</p>
      )}
    </div>
  );
}
