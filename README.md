# Retail Vision

Store analytics from existing CCTV cameras: footfall, zone occupancy and dwell,
queue length and wait, and heatmaps. An edge agent in the store analyses video
locally and sends only counts to the cloud; video never leaves the premises.

```
edge/   Python agent: RTSP or file → person detection → tracking → per-minute metrics
api/    FastAPI + PostgreSQL: accounts, stores, cameras, zones, devices, ingestion, queries
web/    Next.js dashboard: overview, zone editor with heatmap, store settings
```

## Run it

```bash
docker compose up --build
```

```bash
docker compose exec api python -m scripts.seed_demo
```

Open http://localhost:3000 and sign in with the login the seed prints. The seed
writes **synthetic** history so the charts are not empty, and prints a device token.

To add real measurements from a video (run from `edge/`, Python 3.11+):

```bash
pip install -r requirements.txt
```

```bash
mkdir -p models && curl -L -o models/yolox_s.onnx https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx
```

```bash
python -m agent.main --api http://localhost:8000 --token DEVICE_TOKEN --video CAMERA_ID=clip.mp4 --end-now
```

Without `--video`, the agent reads each camera's RTSP address from the cloud
configuration. `python -m agent.main --config samples/config.json --video cam-1=clip.mp4 --print`
runs fully offline and prints the buckets.

## Tests

```bash
cd edge && pytest
```

```bash
cd api && pytest
```

```bash
cd web && node e2e/smoke.mjs
```

The API tests need a PostgreSQL database (`TEST_DATABASE_URL`, default
`postgresql+psycopg://rv:rv@localhost:5432/retail_vision_test`). The smoke test
needs the stack running with the demo seed loaded.

## How the metrics are defined

All metrics use a person's foot point (bottom centre of the detection box).

| Zone | Metric | Definition |
|---|---|---|
| Counting line | `in`, `out` | Crossings per minute. "In" is the right-hand side walking from the line's first point to its second; the editor shows the arrow. |
| Area | `occupancy_avg`, `occupancy_peak` | People inside for at least 1 s, averaged and maxed over the minute. |
| Area | dwell | Time between entering and leaving, per visit. |
| Queue | same as area | Only people who stay at least 3 s count; dwell is the wait time. |
| Camera | heatmap | Foot points on a 64×36 grid, per hour. |

## Not built yet

Alerts, live-camera hardening (multi-camera load, device install package),
self-serve billing, invitations and the marketing site are later phases.
The person detector is YOLOX-s (Apache-2.0); the weights are downloaded, not committed.
