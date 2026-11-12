"""Edge agent entry point.

Offline, printing buckets from a recorded clip:
    python -m agent.main --config samples/config.json --video cam-1=samples/store.mp4 --print

Connected to the cloud:
    python -m agent.main --api https://api.example.com --token DEVICE_TOKEN
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from pathlib import Path

from .buffer import Outbox
from .contract import CameraConfig, EdgeConfig, MetricsBatch
from .detector import YoloxDetector
from .pipeline import run_camera
from .sources import file_frames, is_live, live_frames, video_duration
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
    p.add_argument("--print", dest="echo", action="store_true", help="print batches to stdout")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    uplink = Uplink(args.api, args.token) if args.api and args.token else None
    if args.config:
        config = EdgeConfig.model_validate(json.loads(Path(args.config).read_text()))
    elif uplink:
        config = uplink.fetch_config()
    else:
        p.error("give --config, or --api and --token")

    overrides = dict(v.split("=", 1) for v in args.video)
    outbox = Outbox(args.outbox) if uplink else None
    lock = threading.Lock()

    def handle(batch: MetricsBatch) -> None:
        with lock:
            if args.echo:
                print_batch(batch)
            if outbox is not None and uplink is not None:
                outbox.put(batch)
                uplink.drain(outbox)

    def work(camera: CameraConfig) -> None:
        source = overrides.get(camera.id, camera.source)
        if not source:
            log.warning("camera %s has no source, skipping", camera.name)
            return
        if is_live(source):
            frames = live_frames(source, args.fps)
        else:
            start = time.time() - video_duration(source) if args.end_now else time.time()
            frames = file_frames(source, args.fps, start)
        detector = YoloxDetector(args.model)  # one session per camera thread
        for batch in run_camera(camera, frames, detector, args.fps):
            handle(batch)
        log.info("camera %s finished", camera.name)

    threads = [threading.Thread(target=work, args=(c,), daemon=True) for c in config.cameras]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        log.info("stopping")
    if outbox is not None and uplink is not None:
        uplink.drain(outbox, max_attempts=3)
        if outbox.pending():
            log.warning("%d batches still queued in %s", outbox.pending(), args.outbox)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
