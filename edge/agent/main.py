"""Edge agent entry point.

Offline, printing buckets from a recorded clip:
    python -m agent.main --config samples/config.json --video cam-1=samples/store.mp4 --print

Connected to the cloud (runs until stopped, follows zone changes made in the dashboard):
    python -m agent.main --api https://api.example.com --token DEVICE_TOKEN

A camera's source is an RTSP/HTTP address, "webcam:0" for this computer's
camera, or a path to a video file.
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import logging
import sys
import threading
import time
from pathlib import Path

from .audio import AudioReader
from .buffer import Outbox
from .calls import Answerer, CallLibrary, PatternWatcher
from .follow import Controller, FollowSettings, Follower, FollowStore
from .language import assign, features
from .speaker import CameraLogin, SoundLibrary, Speakers, to_alaw
from .contract import CameraConfig, EdgeConfig, MetricsBatch
from .detector import BIRD, CAT, DOG, PERSON, YoloxDetector
from .live import LiveHub, LiveServer
from .pipeline import run_camera
from .sources import file_frames, is_live, live_frames, rotator, video_duration
from .supervisor import Supervisor
from .uplink import Uplink

log = logging.getLogger("agent")
DEFAULT_MODEL = Path(__file__).resolve().parent.parent / "models" / "yolox_s.onnx"


def print_batch(batch: MetricsBatch) -> None:
    for b in batch.buckets:
        print(f"{b.bucket_start:%H:%M} {b.camera_id} {b.zone_id:<12} {b.metric:<15} {b.value:g}")
    for d in batch.dwell_samples:
        print(f"{d.ended_at:%H:%M:%S} dwell {d.zone_id:<12} {d.seconds:.1f}s")
    for h in batch.heatmaps:
        print(f"{h.hour_start:%H:%M} heatmap {h.camera_id} points={sum(map(sum, h.grid))}")
    for a in batch.audio_minutes:
        print(f"{a.minute_start:%H:%M} {a.camera_id} sound avg {a.level_avg_db} dB, peak {a.level_peak_db} dB, "
              f"calls {a.calls}, loud {a.loud_s}s")
    for r in batch.reference_frames:
        print(f"reference frame {r.camera_id} ({len(r.jpeg_base64) * 3 // 4 // 1024} KiB)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Retail vision edge agent")
    p.add_argument("--config", help="local EdgeConfig JSON (instead of fetching from the API)")
    p.add_argument("--api", help="cloud API base URL")
    p.add_argument("--token", help="device token")
    p.add_argument("--video", action="append", default=[], metavar="CAMERA_ID=PATH",
                   help="use a recorded file as that camera's source (repeatable)")
    p.add_argument("--end-now", action="store_true",
                   help="timestamp recorded files so that they end at the current time")
    p.add_argument("--model", default=str(DEFAULT_MODEL))
    p.add_argument("--fps", type=float, default=5.0)
    p.add_argument("--outbox", default="outbox.sqlite")
    p.add_argument("--reload-seconds", type=float, default=60.0,
                   help="how often to check the cloud for changed cameras and zones")
    p.add_argument("--frame-seconds", type=float, default=300.0,
                   help="how often to send a fresh still image of each camera")
    p.add_argument("--live-port", type=int, default=8001,
                   help="port for the live video and counts on this computer (0 turns it off)")
    p.add_argument("--live-origins", default="http://localhost:3000,http://127.0.0.1:3000",
                   help="dashboard addresses allowed to read the live counts, comma separated")
    p.add_argument("--live-fps", type=float, default=15.0, help="maximum frame rate of the live video")
    p.add_argument("--no-audio", action="store_true", help="do not read the cameras' microphones")
    p.add_argument("--sounds-dir", default="sounds", help="folder for uploaded sounds and speaker settings")
    p.add_argument("--realtime-files", action="store_true",
                   help="play recorded files at their own speed (for demos of the live view)")
    p.add_argument("--log-file", help="also write the log to this file")
    p.add_argument("--print", dest="echo", action="store_true", help="print batches to stdout")
    args = p.parse_args(argv)
    # Log to stdout, not stderr: Windows PowerShell 5 can treat a program's
    # stderr output as a failure and stop the script that started it.
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", handlers=handlers)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise
    # If a native library (ONNX Runtime, OpenCV) crashes, print the Python stack
    # of every thread first, so the log shows which step it was.
    crash_file = open(f"{args.log_file}.crash", "w", encoding="utf-8") if args.log_file else sys.stdout
    faulthandler.enable(file=crash_file, all_threads=True)
    log.info("agent starting: python %s, %s", sys.version.split()[0], sys.platform)

    uplink = Uplink(args.api, args.token) if args.api and args.token else None
    if args.config:
        config = EdgeConfig.model_validate(json.loads(Path(args.config).read_text()))
    elif uplink:
        config = uplink.fetch_config()
    else:
        p.error("give --config, or --api and --token")

    overrides = dict(v.split("=", 1) for v in args.video)
    hub = LiveHub() if args.live_port else None
    speakers = Speakers(SoundLibrary(args.sounds_dir))
    follow_store = FollowStore(args.sounds_dir)
    calls = CallLibrary(args.sounds_dir)
    answerer = Answerer(calls, play=lambda cam, wav, why: speakers.play_async(cam, to_alaw(wav, 10), why))
    watcher = PatternWatcher(calls)
    if hub is not None:
        hub.speakers = speakers
        hub.save_follow = follow_store.save
        hub.calls, hub.answerer, hub.watcher = calls, answerer, watcher
    live_server = None
    if hub is not None:
        try:
            live_server = LiveServer(hub, args.live_port, [o.strip() for o in args.live_origins.split(",") if o.strip()],
                                     max_fps=args.live_fps).start()
        except OSError as exc:
            log.warning("live view off: port %d unavailable (%s)", args.live_port, exc)
    outbox = Outbox(args.outbox) if uplink else None
    lock = threading.Lock()

    def handle(batch: MetricsBatch) -> None:
        with lock:
            if args.echo:
                print_batch(batch)
            if outbox is not None and uplink is not None:
                outbox.put(batch)
                uplink.drain(outbox)

    def context(camera_id: str) -> dict:
        """What was going on when a sound was heard: which birds were moving, any intruders."""
        if hub is None:
            return {}
        cam = hub.snapshot()[1].get(camera_id, {})
        moving = [b["name"] for b in (cam.get("birds") or {}).values() if b.get("in_view") and b.get("active")]
        return {"moving": moving, "intruders": bool(cam.get("intruders"))}

    def start_audio(camera: CameraConfig, source: str, stop: threading.Event) -> None:
        def minutes(recs):
            handle(MetricsBatch(audio_minutes=recs))

        def clip(samples, start, peak):
            feat = features(samples)
            call = calls.save(camera.id, samples, start, peak, feat=feat, context=context(camera.id))
            model = calls.vocabulary(camera.id).get("model")
            type_id = call.type if call is not None else (assign(model, feat) if model and feat is not None else None)
            pattern = watcher.heard(camera.id, type_id, start)
            if pattern:
                log.info("pattern heard on %s: %s", camera.name, pattern["sequence"])
            answerer.heard(camera.id, type_id)

        reader = AudioReader(
            camera.id, source, stop, on_minutes=minutes,
            on_pcm=(lambda pcm: hub.publish_pcm(camera.id, pcm)) if hub is not None else None,
            on_state=(lambda st: hub.publish_audio_state(camera.id, st)) if hub is not None else None,
            realtime_files=args.realtime_files,
            muted=lambda: speakers.recently_played(camera.id),
            on_clip=clip,
        ).start()
        if hub is not None:
            hub.audio_readers[camera.id] = reader

    def work(camera: CameraConfig, stop: threading.Event) -> None:
        source = overrides.get(camera.id, camera.source)
        if not source:
            log.warning("camera %s has no source, skipping", camera.name)
            return
        follower = None
        try:
            on_frame = (lambda f: hub.publish_frame(camera.id, f)) if hub is not None else None
            speakers.configure(camera.id, source)
            turn = rotator(camera.rotation)
            if is_live(source):
                frames = live_frames(source, args.fps, stop, on_frame=on_frame, transform=turn)
            else:
                start = time.time() - video_duration(source) if args.end_now else time.time()
                frames = file_frames(source, args.fps, start, stop, on_frame=on_frame, realtime=args.realtime_files,
                                     transform=turn)
            # one session per camera thread; bird cameras also look for cats, dogs and people
            classes = (BIRD, CAT, DOG, PERSON) if camera.subject == "birds" else (PERSON,)
            detector = YoloxDetector(args.model, classes=classes)
            if not args.no_audio:
                start_audio(camera, source, stop)
            def on_event(kind, detail):
                calls.record_event(camera.id, kind)
                speakers.on_bird_event(camera.id, kind, detail)
            follower = None
            login = CameraLogin.from_source(source)
            if login is not None:
                follower = Follower(Controller(login), rotation=camera.rotation)
                follower.settings = follow_store.load().get(camera.id, FollowSettings())
                if hub is not None:
                    hub.followers[camera.id] = follower
            for batch in run_camera(camera, frames, detector, args.fps, args.frame_seconds, hub=hub,
                                    on_event=on_event, follower=follower):
                handle(batch)
        except Exception:
            log.exception("camera %s failed", camera.name)
            return
        finally:
            if follower is not None:
                follower.settings.enabled = False  # leave the camera still when this worker stops
                follower.update([])
            if hub is not None:
                hub.forget(camera.id)
                hub.followers.pop(camera.id, None)
        log.info("camera %s finished", camera.name)

    # Connected with no local overrides: run until interrupted and follow
    # configuration changes made in the dashboard. Otherwise: run the given
    # sources to their end and exit.
    follow = uplink is not None and not args.config and not overrides
    supervisor = Supervisor(work, fetch=uplink.fetch_config if follow else None)
    supervisor.start(config)
    if follow and not config.cameras:
        log.info("no cameras configured yet; add one in the dashboard")
    try:
        next_poll = time.time() + args.reload_seconds
        while follow or supervisor.alive():
            time.sleep(0.5)
            if follow and time.time() >= next_poll:
                supervisor.poll()
                next_poll = time.time() + args.reload_seconds
    except KeyboardInterrupt:
        log.info("stopping (press Ctrl+C again to quit at once)")
    try:
        supervisor.stop()
        if live_server is not None:
            live_server.stop()
        if outbox is not None and uplink is not None:
            uplink.drain(outbox, max_attempts=3)
            if outbox.pending():
                log.warning("%d batches still queued in %s; they are sent next time", outbox.pending(), args.outbox)
    except KeyboardInterrupt:
        # Unsent counts stay in the outbox file and go out on the next start.
        log.info("quit before finishing; unsent counts are kept for next time")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
