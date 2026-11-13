# Retail Vision

Store analytics from existing CCTV cameras: footfall, zone occupancy and dwell,
queue length and wait, and heatmaps. An edge agent in the store analyses video
locally and sends only counts to the cloud; video never leaves the premises.

```
edge/   Python agent: RTSP or file → person detection → tracking → per-minute metrics
api/    FastAPI + PostgreSQL: accounts, stores, cameras, zones, devices, ingestion, queries
web/    Next.js dashboard: overview, zone editor with heatmap, store settings
```

## Run on Windows with your own camera

Everything runs directly on your PC, without Docker: the API and dashboard as two
background processes, the data in one file (`data\retail-vision.db`), and the camera
agent in Python. It works with a network camera that offers RTSP (IMOU, Dahua,
Hikvision and most CCTV) or a USB webcam.

Install once: [Python 3.12](https://www.python.org/downloads/) (tick "Add python.exe to
PATH"), [Node.js LTS](https://nodejs.org/) and [Git](https://git-scm.com/download/win).
Then, in a new PowerShell window:

```powershell
git clone https://github.com/rabbybhuiyah-crypto/YTP-.git retail-vision
```

```powershell
cd retail-vision
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1
```

The script asks for the camera's IP address and password, installs what it needs (the
first run takes several minutes), opens http://localhost:3000 and prints the login.
Counts appear about a minute after someone walks through the view. Draw your own zones
under the camera's page; the agent follows changes within a minute. Ctrl+C stops
everything. Add `-Reconfigure` to the last command to change the camera. Logs are in
`data\logs`.

**Watching birds.** On a camera's page, switch **People / Birds** to **Birds**. The camera
then looks for birds (and for cats, dogs and people near the cage) instead of counting
people. Turn on **Live** and click each bird on the video to name it; it is recognised
by its colours from then on, so birds that look different from each other work best,
in a cage that is lit. Draw areas such as Perch, Food, Water and Floor. For each bird the
page shows the time it is active or resting, bursts of darting or flapping, chases of
other birds, where it spends its time and its activity by hour, and ranks the **most
naughty** and the **calmest** bird for today, 7 or 30 days. A bird needs to be seen for
10 minutes in the period to be ranked. Thresholds are set for small cage birds such as
budgies, lovebirds and finches.

**Upside-down picture.** For a camera mounted on a ceiling, either turn on the image
flip in the camera's own app (for IMOU: device settings → Image flip), or press
**↻ Rotate** on the camera's page (twice for 180°). Rotate turns the picture for
detection, zones, stills and the live view, and turns existing zones with it. Use one
or the other, not both.

**Microphone.** If the camera sends sound (turn on audio in the camera's app), the
camera page shows a live loudness meter, **Listen live**, calls (chirps and squawks)
per hour, and, after about three days, unusual noise, sudden loud sounds and unusual
silence compared with what is normal for that hour. Sound is analysed on this PC; only
per-minute numbers are stored.

**Speaker.** On the camera page: **Hold to talk** (your voice is recorded in the
browser and sent when you let go), **Your sounds** (add MP3, WAV, M4A and similar files
up to 2 minutes and play them), and for bird cameras an **Automatic response** that
plays a chosen sound when the birds panic or two of them fight, at most once every
10 minutes by default. It uses the camera's web interface (IMOU/Dahua), logging in with
the same user and password as the video. To check that your camera accepts sound and
movement commands, run from the `edge` folder:
`..\.venv\Scripts\python.exe -m agent.ptz probe CAMERA_IP` (it plays only silence and
does not move the camera).

**Bird language.** On a bird camera, every sound the birds make is recorded (a few
seconds each, at most 30 an hour; the newest 300 are kept, plus any you star) and
sorted into kinds of sound by its shape: pitch, rise or fall, length, syllables and
tone. After 15 recordings the camera page shows each kind with a picture of the sound,
lets you hear it, name it ("contact chirp", "alarm") and play it to the birds, and
gives hints about when it happens: time of day, just before a panic, while a given bird
is moving, often answered by another sound. Sequences the birds repeat are listed as
patterns and recognised live. **Talk back** answers a sound with the reply you chose
for its kind (the same sound, another kind, or nothing), after a short pause, at most
every 2 minutes and 10 times an hour by default; the microphone ignores the camera's
own speaker while it plays. This does not translate; it shows which sounds the birds
use, when and in what order. Playing their sounds back can excite or stress birds:
start rarely and quietly. Recordings stay on this PC in `data\sounds\calls`.

**Auto-follow (pan/tilt cameras).** On the camera page, **Follow the birds** (or
people) turns the camera so they stay near the middle of the picture: all birds or one
you choose. It does not move while they are near the middle, and stops when they are
out of sight for two seconds. While the camera turns, activity, area times and the
heatmap pause, because everything in the picture shifts. Hold the arrows to steer by
hand; if the camera goes the wrong way, switch on **Reverse directions**. Steering uses
ONVIF if the camera offers it, otherwise the IMOU/Dahua web interface; the camera check
above tells you whether either works. The setting is kept in `data\sounds\follow.json`
and resumes when the agent restarts.

**Live view.** While the agent runs, the camera page plays the camera live (well under
a second behind) with a box and ID on each detected person, and Overview shows live
counts that update several times a second. Both come straight from the agent on
`http://localhost:8001`, which only this PC can reach, so they work in a browser on the
same PC as the agent. The live video is not blurred; put up signage where your local
rules require it. The minute-by-minute charts and history work as before. How often
people are detected depends on the PC's processor (the script asks for up to 10 times
a second).

**Scene description with Google Cloud Vision (optional).** The camera page can show
what Google's Vision API sees in a camera's still image (labels such as "Shelf" or
"Box", and boxes around objects). It is off until you switch it on per camera, analyses
at most one still every 15 minutes (`VISION_INTERVAL_MINUTES`), and sends that still,
with people blurred, to Google. Google bills per image analysed. To set it up, create a
Google Cloud project, enable the Cloud Vision API and billing, create an API key
(APIs & Services → Credentials), then run the script once with `-SetGoogleVisionKey`
and paste the key when asked. It is saved in `data\google-vision.key`.

**IMOU cameras (Ranger 2 and similar).** Find the IP address in the Imou Life app
(device settings → network information) or in your router's device list. The username
is `admin`; the password is the device password, which is the safety code on the label
under the camera unless you changed it. The script uses the standard IMOU/Dahua address
`rtsp://admin:PASSWORD@IP:554/cam/realmonitor?channel=1&subtype=1` (the lower-resolution
stream, which is enough for counting and lighter on the PC). If it will not connect:
turn off video encryption for the camera in the Imou Life app, make sure the PC and
camera are on the same network, and test the address in VLC (Media → Open Network
Stream). The PC must stay on for counting to continue.

The dashboard is reachable only from this PC and uses a fixed local password; do not
expose ports 3000 or 8000 to the internet with this setup.

With Docker instead: `docker compose up --build` runs the API, dashboard and
PostgreSQL; then run the agent from `edge/` as shown below.

## Run it with demo data (Docker)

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

Without `--video`, the agent reads each camera's source from the cloud configuration
(an RTSP address, or `webcam:0`), runs until stopped and follows zone changes. `python -m agent.main --config samples/config.json --video cam-1=clip.mp4 --print`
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
