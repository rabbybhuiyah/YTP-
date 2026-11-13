"use client";
import { useParams } from "next/navigation";
import { BirdsPanel } from "@/components/BirdsPanel";
import { FollowPanel } from "@/components/FollowPanel";
import { LanguagePanel } from "@/components/LanguagePanel";
import { SoundPanel } from "@/components/SoundPanel";
import { SpeakerPanel } from "@/components/SpeakerPanel";
import { useMemo, useState } from "react";
import { Shell } from "@/components/Shell";
import { VisionPanel } from "@/components/VisionPanel";
import { ZoneEditor } from "@/components/ZoneEditor";
import { api, type Camera, type Heatmap, type Me, type Store, type Vision, type Zone } from "@/lib/api";
import { type LiveTrack, liveVideoUrl, useLive } from "@/lib/live";
import { useApi } from "@/lib/useApi";

const HEAT = [{ label: "Off", hours: 0 }, { label: "24 hours", hours: 24 }, { label: "7 days", hours: 168 }];

export default function CameraPage() {
  const { storeId, cameraId } = useParams<{ storeId: string; cameraId: string }>();
  const store = useApi<Store>(`/stores/${storeId}`);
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
  const canEdit = me.data?.role !== "viewer";
  const birdsMode = camera.data?.subject === "birds";
  const [picked, setPicked] = useState<LiveTrack | null>(null);
  const [subjectError, setSubjectError] = useState<string | null>(null);
  const patchCamera = async (change: Partial<Pick<Camera, "subject" | "rotation">>) => {
    if (!camera.data) return;
    try {
      setSubjectError(null);
      await api(`/cameras/${cameraId}`, { method: "PATCH", body: { name: camera.data.name, ...change } });
      camera.reload();
      zones.reload(); // zones turn with the picture
    } catch (e) { setSubjectError((e as Error).message); }
  };
  const setSubject = (subject: "people" | "birds") => {
    if (camera.data && camera.data.subject !== subject) patchCamera({ subject });
  };
  const rotate = () => {
    if (!camera.data) return;
    patchCamera({ rotation: ((camera.data.rotation + 90) % 360) as Camera["rotation"] });
  };
  const subjectWord = birdsMode ? "bird" : "person";

  return (
    <Shell>
      <div className="head">
        <div>
          <h1>{camera.data?.name ?? " "}</h1>
          <p className="small muted">
            {liveOn
              ? `Live · ${liveCam!.people} ${liveCam!.people === 1 ? subjectWord : birdsMode ? "birds" : "people"} in view · detecting ${liveCam!.detect_fps} times a second`
              : birdsMode ? "Watching birds. Draw areas for places like the perch, food and water."
              : "Zones tell the system what to measure in this camera’s view."}
          </p>
        </div>
        <div className="row">
          {canEdit && camera.data && (
            <div className="seg" role="group" aria-label="What this camera watches">
              <button aria-pressed={!birdsMode} onClick={() => setSubject("people")}>People</button>
              <button aria-pressed={birdsMode} onClick={() => setSubject("birds")}>Birds</button>
            </div>
          )}
          {canEdit && camera.data && (
            <button onClick={rotate} title="Turn the picture a quarter turn clockwise. Press twice for an upside-down camera.">
              ↻ Rotate{camera.data.rotation ? ` (${camera.data.rotation}°)` : ""}
            </button>
          )}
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
      {subjectError && <p className="err">{subjectError}</p>}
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
          kinds={birdsMode ? ["area"] : undefined}
          areaHelp={birdsMode ? "Click around a place in the cage, such as a perch, the food or water bowl, or the floor. Name it after the place." : undefined}
          liveTracks={birdsMode ? liveCam?.tracks : undefined}
          pickedTrack={picked?.id ?? null}
          onPickTrack={birdsMode && canEdit ? setPicked : undefined}
        />
      )}
      {birdsMode && camera.data && (
        <BirdsPanel cameraId={cameraId} timeZone={store.data?.timezone ?? "UTC"} canEdit={canEdit}
          live={liveOn ? liveCam : undefined} picked={picked} onClearPick={() => setPicked(null)} />
      )}
      {camera.data && (
        <FollowPanel cameraId={cameraId} follow={liveCam?.follow} birdsMode={birdsMode} canEdit={canEdit} />
      )}
      {camera.data && (
        <SoundPanel cameraId={cameraId} timeZone={store.data?.timezone ?? "UTC"} audio={liveCam?.audio} liveAvailable={!!liveCam} />
      )}
      {birdsMode && camera.data && <LanguagePanel cameraId={cameraId} live={liveCam} canEdit={canEdit} />}
      {camera.data && (
        <SpeakerPanel cameraId={cameraId} live={liveCam} canEdit={canEdit} birdsMode={birdsMode} />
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
            ? <>Where {birdsMode ? "birds spent time" : "people walked"}: <span>fewer</span><span className="ramp" /><span>more</span></>
            : heat.data && <>No heatmap data for this period yet.</>}
        </div>
      )}
    </Shell>
  );
}
