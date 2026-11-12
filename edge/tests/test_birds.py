import numpy as np

from agent.birds import BirdActivity, BirdIdentifier, colour_profile, distance, swatch
from agent.contract import BirdProfile, CameraConfig, ZoneConfig
from agent.geometry import Track
from agent.pipeline import run_camera

W, H = 320, 180
RED, BLUE, YELLOW = (40, 40, 220), (220, 80, 30), (30, 220, 230)  # BGR


def frame_with(*birds):
    """birds: (colour, box) with box normalised x1, y1, x2, y2."""
    f = np.full((H, W, 3), 200, dtype=np.uint8)
    for colour, (x1, y1, x2, y2) in birds:
        f[int(y1 * H):int(y2 * H), int(x1 * W):int(x2 * W)] = colour
    return f


def profile(colour):
    return colour_profile(frame_with((colour, (0.1, 0.1, 0.4, 0.5))), (0.1, 0.1, 0.4, 0.5))


def test_profiles_tell_colours_apart():
    red, blue, red2 = profile(RED), profile(BLUE), profile(RED)
    assert distance(red, red2) < 0.05
    assert distance(red, blue) > 0.9
    assert swatch(red).startswith("hsl(") and swatch(np.r_[np.zeros(36), [0, 0, 1.0]]) == "#eeeeee"


def test_identifier_follows_birds_by_colour_even_when_they_swap_places():
    birds = [BirdProfile(id="mango", name="Mango", profile=profile(YELLOW).tolist()),
             BirdProfile(id="kiwi", name="Kiwi", profile=profile(BLUE).tolist())]
    ident = BirdIdentifier(birds)
    left, right = (0.1, 0.3, 0.3, 0.7), (0.6, 0.3, 0.8, 0.7)
    f = frame_with((YELLOW, left), (BLUE, right))
    out = ident.update(f, [Track(1, 0.2, 0.7, box=left), Track(2, 0.7, 0.7, box=right)])
    assert out[1][0] == "mango" and out[2][0] == "kiwi"
    # new tracks after the birds swapped perches
    f = frame_with((BLUE, left), (YELLOW, right))
    out = ident.update(f, [Track(3, 0.2, 0.7, box=left), Track(4, 0.7, 0.7, box=right)])
    assert out[3][0] == "kiwi" and out[4][0] == "mango"


def test_unknown_bird_is_not_forced_onto_a_name():
    ident = BirdIdentifier([BirdProfile(id="mango", name="Mango", profile=profile(YELLOW).tolist())])
    box = (0.1, 0.3, 0.3, 0.7)
    out = ident.update(frame_with((RED, box)), [Track(1, 0.2, 0.7, box=box)])
    assert out[1][0] is None and out[1][1] is not None  # profile still returned, for naming


def box_at(x, y, size=0.1):
    return Track(1, x, y + size / 2, box=(x - size / 2, y - size / 2, x + size / 2, y + size / 2))


def test_activity_rest_bursts_and_zones():
    perch = ZoneConfig(id="perch", kind="area", name="Perch", points=[(0, 0), (0.5, 0), (0.5, 1), (0, 1)])
    act = BirdActivity("cam", [perch])
    t0 = 1_700_000_040.0
    # 10 s sitting still on the perch at 5 fps
    for i in range(51):
        act.update({"mango": box_at(0.3, 0.5)}, t0 + i * 0.2)
    # then darts right for 1 s: 0.12 per 0.2 s = 0.6 units/s = ~4.2 body lengths/s
    for i in range(1, 6):
        act.update({"mango": box_at(0.3 + 0.12 * i, 0.5)}, t0 + 10 + i * 0.2)
    m = act.flush()[0]
    assert m.bird_id == "mango" and abs(m.seen_s - 11.0) < 0.01
    assert abs(m.rest_s - 10.0) < 0.01 and abs(m.active_s - 1.0) < 0.01
    assert m.bursts == 1  # several fast frames, but at most one burst per second
    assert abs(m.zones["perch"] - 10.2) < 0.3


def test_chase_counts_the_chaser_and_the_chased():
    act = BirdActivity("cam", [])
    t0 = 1_700_000_040.0
    for i in range(6):  # kiwi rushes at mango at ~2 body lengths/s
        ts = t0 + i * 0.2
        act.update({"kiwi": box_at(0.2 + i * 0.06, 0.5), "mango": box_at(0.65, 0.5)}, ts)
    by = {m.bird_id: m for m in act.flush()}
    assert by["kiwi"].chases == 1 and by["mango"].chased == 1
    assert by["mango"].chases == 0


def test_minutes_close_on_the_boundary_and_gaps_are_not_movement():
    act = BirdActivity("cam", [])
    t0 = 1_700_000_040.0
    act.update({"mango": box_at(0.2, 0.5)}, t0 + 59.6)
    act.update({"mango": box_at(0.2, 0.5)}, t0 + 59.8)
    closed = act.update({"mango": box_at(0.2, 0.5)}, t0 + 60.0)
    assert len(closed) == 1 and closed[0].minute_start.timestamp() == t0
    act.update({"mango": box_at(0.9, 0.5)}, t0 + 70.0)  # 10 s gap: not counted as a dash
    assert act.flush()[0].distance == 0


class FakeDetector:
    """Two birds and a cat: a yellow bird flying left to right, a still blue one."""

    def __init__(self):
        self.i = 0

    def detect(self, frame):
        self.i += 1
        x = 0.1 + 0.01 * self.i
        return np.array([
            [x * W, 0.3 * H, (x + 0.15) * W, 0.6 * H, 0.9, 14],
            [0.7 * W, 0.3 * H, 0.85 * W, 0.6 * H, 0.9, 14],
            [0.0, 0.8 * H, 0.1 * W, 1.0 * H, 0.8, 15],
        ], dtype=np.float32)


class Hub:
    def __init__(self):
        self.states = []

    def publish_detection(self, camera_id, name, tracks, state, rate):
        self.states.append((tracks, state))


def test_bird_mode_pipeline_end_to_end():
    cam = CameraConfig(id="cam", name="Cage", subject="birds", birds=[
        BirdProfile(id="mango", name="Mango", profile=profile(YELLOW).tolist()),
        BirdProfile(id="kiwi", name="Kiwi", profile=profile(BLUE).tolist()),
    ])
    det = FakeDetector()

    def frames():
        for i in range(1, 300):  # 60 s at 5 fps
            x = 0.1 + 0.01 * i
            yield frame_with((YELLOW, (x, 0.3, x + 0.15, 0.6)), (BLUE, (0.7, 0.3, 0.85, 0.6))), 1_700_000_040.0 + i * 0.2

    hub = Hub()
    batches = list(run_camera(cam, frames(), det, fps=5, hub=hub))
    minutes = [m for b in batches for m in b.bird_minutes]
    by = {m.bird_id: m for m in minutes}
    assert set(by) == {"mango", "kiwi"}
    assert by["mango"].distance > by["kiwi"].distance
    assert by["kiwi"].rest_s > 50
    assert not any(b.buckets for b in batches)  # no people metrics in bird mode
    tracks, state = hub.states[-1]
    assert {t.label for t in tracks} == {"Mango", "Kiwi"}
    assert state["intruders"] == {"cat": 1}
    assert state["birds"]["kiwi"]["in_view"] is True
    assert all(len(t["profile"]) == 39 for t in state["tracks"])
