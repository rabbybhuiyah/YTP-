"use client";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";
import { Shell } from "@/components/Shell";
import { VisionPanel } from "@/components/VisionPanel";
import { ZoneEditor } from "@/components/ZoneEditor";
import type { Camera, Heatmap, Me, Vision, Zone } from "@/lib/api";
import { liveVideoUrl, useLive } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const HEAT = [{ label: "Off", hours: 0 }, { label: "24 hours", hours: 24 }, { label: "7 days", hours: 168 }];

export default function CameraPage() {
  const { cameraId } = useParams<{ cameraId: string }>();
  const [hours, setHours] = useState(24);
  const me = useApi<Me>("/auth/me");
  const camera = useApi<Camera>(`/cameras/${cameraId}`, 60_000); // picks up new stills
  const zones = useApi<Zone[]>(`/cameras/${cameraId}/zones`);
  const heatPath = useMemo(() => {
    if (!hours) return null;
    const to = new Date();
    return `/cameras/${cameraId}/heatmap?from=${new Date(to.getTime() - hours * 3_600_000).toISOString()}&to=${to.toISOString()}`;
  }, [cameraId, hours]);
  const heat = useApi<Heatmap>(heatPath);
  const vision = useApi<Vision>(`/cameras/${cameraId}/vision`, 60_000);
  const [showObjects, setShowObjects] = useState(true);
  const live = useLive();
  const liveCam = live?.cameras[cameraId];
  const [wantLive, setWantLive] = useState(true);
  const [liveFailed, setLiveFailed] = useState(0); // bumping it retries the stream
  const liveOn = wantLive && !!liveCam && liveFailed === 0;
  const objects = showObjects && vision.data?.latest && !vision.data.latest.error ? vision.data.latest.objects : [];
  const showHeat = hours > 0 && heat.data && heat.data.max > 0;

  return (
    <Shell>
      <div className="head">
        <div>
          <h1>{camera.data?.name ?? " "}</h1>
          <p className="small muted">
            {liveOn
              ? `Live · ${liveCam!.people} ${liveCam!.people === 1 ? "person" : "people"} in view · detecting ${liveCam!.detect_fps} times a second`
              : "Zones tell the system what to measure in this camera’s view."}
          </p>
        </div>
        <div className="row">
          <div className="seg" role="group" aria-label="View">
            <button aria-pressed={liveOn} disabled={!liveCam} onClick={() => { setWantLive(true); setLiveFailed(0); }}
              title={liveCam ? "Live video from the agent on this computer" : "Live view needs the agent running on this computer"}>
              {liveOn && <span className="live-dot" />}Live
            </button>
            <button aria-pressed={!liveOn} onClick={() => setWantLive(false)}>Still</button>
          </div>
          <span className="small muted">Heatmap</span>
          <div className="seg" role="group" aria-label="Heatmap period">
            {HEAT.map((h) => (
              <button key={h.label} aria-pressed={h.hours === hours} onClick={() => setHours(h.hours)}>{h.label}</button>
            ))}
          </div>
        </div>
      </div>
      {camera.error && <p className="err">{camera.error}</p>}
      {camera.data && zones.data && (
        <ZoneEditor
          camera={camera.data}
          zones={zones.data}
          canEdit={me.data?.role !== "viewer"}
          heatmap={showHeat ? heat.data : null}
          objects={liveOn ? [] : objects}
          liveSrc={liveOn ? `${liveVideoUrl(cameraId)}?t=${liveFailed}` : null}
          liveZones={liveCam?.zones}
          onLiveError={() => setLiveFailed((n) => n + 1)}
          onChanged={zones.reload}
        />
      )}
      {camera.data && (
        <VisionPanel
          cameraId={cameraId}
          vision={vision.data}
          canEdit={me.data?.role !== "viewer"}
          showObjects={showObjects}
          onShowObjects={setShowObjects}
          onChanged={vision.reload}
        />
      )}
      {hours > 0 && (
        <div className="row small muted" style={{ marginTop: 10 }}>
          {showHeat
            ? <>Where people walked: <span>fewer</span><span className="ramp" /><span>more</span></>
            : heat.data && <>No heatmap data for this period yet.</>}
        </div>
      )}
    </Shell>
  );
}
