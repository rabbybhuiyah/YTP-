from datetime import datetime, timezone

from agent.aggregator import CameraAggregator
from agent.contract import CameraConfig, ZoneConfig
from agent.geometry import Track, point_in_polygon
from agent.metrics.footfall import FootfallCounter
from agent.metrics.heatmap import HeatmapAccumulator
from agent.metrics.occupancy import ZoneOccupancy
from agent.metrics.queue import QueueMonitor

LINE = ((0.2, 0.5), (0.8, 0.5))
SQUARE = [(0.4, 0.4), (0.6, 0.4), (0.6, 0.6), (0.4, 0.6)]


def walk(counter, tid, ys, x=0.5, t0=0.0):
    ins = outs = 0
    for i, y in enumerate(ys):
        a, b = counter.update([Track(tid, x, y)], t0 + i * 0.2)
        ins += a
        outs += b
    return ins, outs


def test_footfall_counts_each_direction():
    c = FootfallCounter(*LINE)
    ins = outs = 0
    for tid in range(7):  # moving down the image = in
        a, b = walk(c, tid, [0.3, 0.4, 0.48, 0.55, 0.7])
        ins, outs = ins + a, outs + b
    for tid in range(100, 103):  # moving up = out
        a, b = walk(c, tid, [0.7, 0.6, 0.52, 0.45, 0.3])
        ins, outs = ins + a, outs + b
    assert (ins, outs) == (7, 3)


def test_footfall_ignores_crossing_beyond_segment_ends():
    c = FootfallCounter(*LINE)
    assert walk(c, 1, [0.3, 0.7], x=0.9) == (0, 0)


def test_footfall_loitering_near_line_counts_each_real_crossing_once():
    c = FootfallCounter(*LINE)
    assert walk(c, 1, [0.45, 0.47, 0.49, 0.49, 0.48, 0.52, 0.53]) == (1, 0)


def test_footfall_swapping_points_flips_direction():
    c = FootfallCounter(LINE[1], LINE[0])
    assert walk(c, 1, [0.3, 0.7]) == (0, 1)


def test_point_in_polygon():
    assert point_in_polygon((0.5, 0.5), SQUARE)
    assert not point_in_polygon((0.7, 0.5), SQUARE)


def test_occupancy_and_dwell():
    z = ZoneOccupancy(SQUARE, min_presence=1.0, grace=2.0)
    counts = []
    ended = []
    for i in range(51):  # 10 s inside for track 1, track 2 never enters
        n, e = z.update([Track(1, 0.5, 0.5), Track(2, 0.9, 0.9)], i * 0.2)
        counts.append(n)
        ended += e
    assert counts[0] == 0  # not yet present for min_presence
    assert counts[-1] == 1
    for i in range(51, 70):  # track 1 walks out
        n, e = z.update([Track(1, 0.9, 0.5)], i * 0.2)
        ended += e
    assert n == 0
    assert len(ended) == 1 and abs(ended[0] - 10.0) < 0.01


def test_occupancy_bridges_short_dropout():
    z = ZoneOccupancy(SQUARE, min_presence=1.0, grace=2.0)
    ended = []
    for i in range(60):
        tracks = [] if 20 <= i < 25 else [Track(1, 0.5, 0.5)]  # 1 s gap
        ended += z.update(tracks, i * 0.2)[1]
    ended += z.flush()
    assert len(ended) == 1


def test_occupancy_drops_people_clipping_the_zone():
    z = ZoneOccupancy(SQUARE, min_presence=1.0)
    z.update([Track(1, 0.5, 0.5)], 0.0)
    z.update([Track(1, 0.5, 0.5)], 0.4)
    assert z.flush() == []


def test_queue_only_counts_people_who_stay():
    q = QueueMonitor(SQUARE)  # min_presence 3 s
    n = 0
    for i in range(30):  # 6 s: track 1 waits, track 2 passes through for 1 s
        tracks = [Track(1, 0.5, 0.5)]
        if i < 5:
            tracks.append(Track(2, 0.45, 0.45))
        n, _ = q.update(tracks, i * 0.2)
    assert n == 1
    assert [round(s, 1) for s in q.flush()] == [5.8]


def test_heatmap_grid():
    h = HeatmapAccumulator(rows=36, cols=64)
    h.update([Track(1, 0.0, 0.0), Track(2, 1.0, 1.0), Track(3, 0.5, 0.5), Track(4, 1.5, 0.5)])
    grid = h.take()
    assert grid[0][0] == 1 and grid[35][63] == 1 and grid[18][32] == 1
    assert sum(map(sum, grid)) == 3
    assert h.is_empty()


def test_aggregator_emits_minute_buckets():
    cam = CameraConfig(id="cam", name="Entrance", zones=[
        ZoneConfig(id="door", kind="line", name="Door", points=list(LINE)),
        ZoneConfig(id="promo", kind="area", name="Promo", points=SQUARE),
    ])
    agg = CameraAggregator(cam)
    t0 = 1_700_000_040.0  # exactly on a minute boundary
    batches = []
    for i in range(600):  # two minutes at 5 fps
        ts = t0 + i * 0.2
        tracks = [Track(1, 0.5, 0.5)] if i < 300 else []
        if i == 10:
            tracks.append(Track(2, 0.3, 0.4))
        if i == 11:
            tracks.append(Track(2, 0.3, 0.6))  # crosses the door line inward
        batches.append(agg.update(tracks, ts))
    batches.append(agg.flush(t0 + 120))

    buckets = {(b.bucket_start, b.zone_id, b.metric): b.value for batch in batches for b in batch.buckets}
    m0 = datetime.fromtimestamp(t0, tz=timezone.utc)
    m1 = datetime.fromtimestamp(t0 + 60, tz=timezone.utc)
    assert buckets[(m0, "door", "in")] == 1
    assert buckets[(m0, "door", "out")] == 0
    assert buckets[(m1, "door", "in")] == 0
    assert buckets[(m0, "promo", "occupancy_peak")] == 1
    assert 0.95 < buckets[(m0, "promo", "occupancy_avg")] <= 1.0
    assert buckets[(m1, "promo", "occupancy_avg")] == 0

    dwell = [d for batch in batches for d in batch.dwell_samples]
    assert len(dwell) == 1 and abs(dwell[0].seconds - 59.8) < 0.01
    heat = [h for batch in batches for h in batch.heatmaps]
    # the hour-so-far is resent each minute; the last one holds everything
    assert len({h.hour_start for h in heat}) == 1
    assert [sum(map(sum, h.grid)) for h in heat] == [302, 302]


def test_heatmap_starts_empty_each_hour():
    agg = CameraAggregator(CameraConfig(id="cam", name="c"))
    t0 = 1_700_002_800.0 - 60  # one minute before an hour boundary
    batches = [agg.update([Track(1, 0.5, 0.5)], t0 + i) for i in range(0, 121, 10)]
    batches.append(agg.flush(t0 + 120))
    by_hour = {}
    for b in batches:
        for h in b.heatmaps:
            by_hour[h.hour_start] = sum(map(sum, h.grid))
    assert sorted(by_hour.values()) == [6, 7]
