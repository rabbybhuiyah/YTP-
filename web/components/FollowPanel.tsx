"use client";
import { useState } from "react";
import type { Bird } from "@/lib/api";
import { type FollowState, agent } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const ARROWS: { label: string; aria: string; pan: number; tilt: number; area: string }[] = [
  { label: "▲", aria: "Up", pan: 0, tilt: 1, area: "1 / 2" },
  { label: "◀", aria: "Left", pan: -1, tilt: 0, area: "2 / 1" },
  { label: "▶", aria: "Right", pan: 1, tilt: 0, area: "2 / 3" },
  { label: "▼", aria: "Down", pan: 0, tilt: -1, area: "3 / 2" },
];

/** Auto-follow for a pan/tilt camera, plus arrows to steer it by hand. */
export function FollowPanel({ cameraId, follow: liveFollow, birdsMode, canEdit }: {
  cameraId: string; follow: FollowState | null | undefined; birdsMode: boolean; canEdit: boolean;
}) {
  const birds = useApi<Bird[]>(birdsMode ? `/cameras/${cameraId}/birds` : null);
  const [error, setError] = useState<string | null>(null);
  // Show a change at once; the agent's confirmation arrives a moment later over the live feed.
  const [pending, setPending] = useState<{ change: Partial<FollowState>; until: number } | null>(null);
  const [now, setNow] = useState(0);
  if (!liveFollow) return null; // not a network camera, or the agent is not running on this computer
  const follow: FollowState = pending && now < pending.until ? { ...liveFollow, ...pending.change } : liveFollow;

  const save = async (change: Partial<FollowState>) => {
    setError(null);
    const t = Date.now();
    setNow(t);
    setPending({ change, until: t + 2000 });
    setTimeout(() => setNow(Date.now()), 2100);
    const next = { enabled: follow.enabled, target: follow.target, reverse: follow.reverse, ...change };
    try { await agent(`/cameras/${cameraId}/follow`, { method: "PUT", json: next }); }
    catch (e) { setError((e as Error).message); }
  };
  const steer = async (pan: number, tilt: number) => {
    setError(null);
    try { await agent(`/cameras/${cameraId}/ptz`, { method: "POST", json: { pan: pan * 0.5, tilt: tilt * 0.5 } }); }
    catch (e) { setError((e as Error).message); }
  };
  const what = birdsMode ? "the birds" : "people";

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-start" }}>
        <div style={{ flex: 1, minWidth: 260 }}>
          <h2>Follow {what} {follow.moving && <span className="live-badge">turning…</span>}</h2>
          <p className="small muted" style={{ marginTop: 2 }}>
            The camera turns to keep {what} near the middle of the picture. While it turns, activity, area times and the
            heatmap pause, because everything in the picture shifts.
          </p>
          {canEdit && (
            <div className="row" style={{ marginTop: 10, gap: 14 }}>
              <label className="row small" style={{ margin: 0, gap: 6 }}>
                <input type="checkbox" style={{ width: "auto" }} checked={follow.enabled}
                  onChange={(e) => save({ enabled: e.target.checked })} />
                Follow {what}
              </label>
              {birdsMode && (
                <select aria-label="Which bird to follow" style={{ width: "auto" }} value={follow.target ?? ""}
                  onChange={(e) => save({ target: e.target.value || null })}>
                  <option value="">All birds</option>
                  {birds.data?.map((b) => <option key={b.id} value={b.id}>Only {b.name}</option>)}
                </select>
              )}
              <label className="row small" style={{ margin: 0, gap: 6 }}
                title="Turn this on if the camera moves the wrong way, e.g. when its own app flips the image.">
                <input type="checkbox" style={{ width: "auto" }} checked={follow.reverse}
                  onChange={(e) => save({ reverse: e.target.checked })} />
                Reverse directions
              </label>
            </div>
          )}
          <p className="small muted" style={{ marginTop: 8 }}>
            {follow.method ? `Steering over ${follow.method === "onvif" ? "ONVIF" : "the camera’s web interface"}. ` : ""}
            Try the arrows first: if the camera moves the wrong way, switch on Reverse directions.
          </p>
          {(error || follow.error) && <p className="err" style={{ marginTop: 6 }}>{error ?? follow.error}</p>}
        </div>
        {canEdit && (
          <div className="ptz" role="group" aria-label="Move the camera (hold)">
            {ARROWS.map((a) => (
              <button key={a.aria} aria-label={`Move ${a.aria}`} style={{ gridArea: a.area }}
                onPointerDown={() => steer(a.pan, a.tilt)} onPointerUp={() => steer(0, 0)} onPointerLeave={(e) => e.buttons && steer(0, 0)}
                onKeyDown={(e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) { e.preventDefault(); void steer(a.pan, a.tilt); } }}
                onKeyUp={(e) => { if (e.key === " " || e.key === "Enter") void steer(0, 0); }}>
                {a.label}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
