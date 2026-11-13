import base64
from datetime import datetime, timezone

from app.models import Store
from app.services import queries

DAY = "from=2026-11-12T00:00:00Z&to=2026-11-13T00:00:00Z"


def bucket(t, zone, metric, minute, value):
    return {"camera_id": t.camera["id"], "zone_id": zone["id"], "metric": metric,
            "bucket_start": f"2026-11-12T{minute}:00Z", "value": value}


def push(t, **batch):
    r = t.client.post("/edge/v1/metrics", json=batch, headers=t.edge)
    assert r.status_code == 200, r.text
    return r.json()


def series(t, query):
    r = t.client.get(f"/stores/{t.store['id']}/timeseries?{query}&{DAY}")
    assert r.status_code == 200, r.text
    return [(p["t"][11:16], p["value"]) for p in r.json()["points"]]


def test_edge_config_round_trip(acme):
    cfg = acme.client.get("/edge/v1/config", headers=acme.edge).json()
    assert cfg["store_id"] == acme.store["id"]
    cam = cfg["cameras"][0]
    assert cam["source"] == "rtsp://user:pw@10.0.0.5/stream"
    assert [z["kind"] for z in cam["zones"]] == ["line", "area", "queue"]
    devices = acme.client.get(f"/stores/{acme.store['id']}/devices").json()
    assert devices[0]["last_seen_at"] is not None and "token" not in devices[0]


def test_stream_url_is_not_stored_in_clear_or_returned_to_the_dashboard(acme, db):
    from app.models import Camera

    assert "10.0.0.5" not in db.get(Camera, acme.camera["id"]).rtsp_url_encrypted
    assert "rtsp" not in acme.client.get(f"/cameras/{acme.camera['id']}").text


def test_retried_batch_is_applied_once(acme):
    batch = dict(
        batch_id="batch-0001",
        buckets=[bucket(acme, acme.line, "in", "10:00", 4), bucket(acme, acme.line, "in", "10:01", 6)],
        dwell_samples=[{"zone_id": acme.area["id"], "ended_at": "2026-11-12T10:00:30Z", "seconds": 20},
                       {"zone_id": acme.area["id"], "ended_at": "2026-11-12T10:00:40Z", "seconds": 40}],
    )
    assert push(acme, **batch)["duplicate"] is False
    again = push(acme, **batch)
    assert again["duplicate"] is True and again["dwell_samples"] == 0
    assert series(acme, "metric=in&granularity=hour") == [("10:00", 10.0)]
    assert series(acme, "metric=dwell_avg&granularity=hour") == [("10:00", 30.0)]


def test_later_value_for_same_minute_replaces_earlier(acme):
    push(acme, batch_id="batch-0001", buckets=[bucket(acme, acme.line, "in", "10:00", 4)])
    push(acme, batch_id="batch-0002", buckets=[bucket(acme, acme.line, "in", "10:00", 5)])
    assert series(acme, "metric=in&granularity=minute") == [("10:00", 5.0)]


def test_timeseries_aggregation_rules(acme):
    z2 = acme.client.post(f"/cameras/{acme.camera['id']}/zones", json={
        "kind": "area", "name": "Aisle", "points": [[0, 0], [0.2, 0], [0.2, 0.2]]}).json()
    push(acme, batch_id="batch-0001", buckets=[
        bucket(acme, acme.line, "in", "10:00", 3), bucket(acme, acme.line, "in", "10:30", 2),
        bucket(acme, acme.line, "in", "11:00", 7), bucket(acme, acme.line, "out", "10:00", 1),
        bucket(acme, acme.area, "occupancy_avg", "10:00", 2), bucket(acme, acme.area, "occupancy_avg", "10:01", 4),
        bucket(acme, z2, "occupancy_avg", "10:00", 1), bucket(acme, z2, "occupancy_avg", "10:01", 1),
        bucket(acme, acme.area, "occupancy_peak", "10:00", 3), bucket(acme, acme.area, "occupancy_peak", "10:01", 6),
        bucket(acme, acme.queue, "occupancy_avg", "10:00", 9),
    ])
    assert series(acme, "metric=in&granularity=hour") == [("10:00", 5.0), ("11:00", 7.0)]
    assert series(acme, "metric=in&granularity=day") == [("00:00", 12.0)]
    # each zone is averaged over time, then zones are added: (2+4)/2 + (1+1)/2
    assert series(acme, "metric=occupancy_avg&granularity=hour&kind=area") == [("10:00", 4.0)]
    assert series(acme, f"metric=occupancy_avg&granularity=hour&zone_id={acme.area['id']}") == [("10:00", 3.0)]
    assert series(acme, "metric=occupancy_peak&granularity=hour&kind=area") == [("10:00", 6.0)]
    assert series(acme, "metric=occupancy_avg&granularity=hour&kind=queue") == [("10:00", 9.0)]


def test_hour_buckets_follow_store_timezone(acme):
    acme.client.patch(f"/stores/{acme.store['id']}", json={"name": "S", "timezone": "Asia/Kolkata"})  # UTC+5:30
    push(acme, batch_id="batch-0001", buckets=[
        bucket(acme, acme.line, "in", "10:15", 1), bucket(acme, acme.line, "in", "10:45", 1)])
    # 10:15Z is 15:45 local and 10:45Z is 16:15 local: two different local hours,
    # starting at 15:00 and 16:00 local, which are 09:30Z and 10:30Z
    assert series(acme, "metric=in&granularity=hour") == [("09:30", 1.0), ("10:30", 1.0)]


def test_summary(acme, db):
    def b(zone, metric, stamp, value):
        return {"camera_id": acme.camera["id"], "zone_id": zone["id"], "metric": metric,
                "bucket_start": stamp, "value": value}

    push(acme, batch_id="batch-0001",
         buckets=[
             b(acme.line, "in", "2026-11-12T09:00:00Z", 30), b(acme.line, "in", "2026-11-12T11:58:00Z", 5),
             b(acme.line, "in", "2026-11-11T09:00:00Z", 20),
             b(acme.line, "in", "2026-11-11T18:00:00Z", 50),  # later yesterday than "now": excluded
             b(acme.area, "occupancy_avg", "2026-11-12T11:57:00Z", 8),
             b(acme.area, "occupancy_avg", "2026-11-12T11:58:00Z", 3),
             b(acme.queue, "occupancy_avg", "2026-11-12T11:30:00Z", 4),  # too old to be "now"
         ],
         dwell_samples=[
             {"zone_id": acme.area["id"], "ended_at": "2026-11-12T09:00:00Z", "seconds": 30},
             {"zone_id": acme.area["id"], "ended_at": "2026-11-12T10:00:00Z", "seconds": 50},
             {"zone_id": acme.queue["id"], "ended_at": "2026-11-12T10:00:00Z", "seconds": 90},
             {"zone_id": acme.queue["id"], "ended_at": "2026-11-11T10:00:00Z", "seconds": 60},
         ])
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    s = queries.summary(db, db.get(Store, acme.store["id"]), now=now)
    assert (s.visitors_today.value, s.visitors_today.previous) == (35, 20)
    assert s.occupancy_now.value == 3
    assert s.queue_length_now.value is None
    assert (s.avg_dwell_seconds.value, s.avg_dwell_seconds.previous) == (40, None)
    assert (s.avg_wait_seconds.value, s.avg_wait_seconds.previous) == (90, 60)
    assert acme.client.get(f"/stores/{acme.store['id']}/summary").status_code == 200


def test_heatmaps_sum_over_range_and_bad_grids_are_skipped(acme):
    grid = [[0] * 64 for _ in range(36)]
    grid[2][3] = 5
    res = push(acme, batch_id="batch-0001", heatmaps=[
        {"camera_id": acme.camera["id"], "hour_start": "2026-11-12T10:00:00Z", "grid": grid},
        {"camera_id": acme.camera["id"], "hour_start": "2026-11-12T11:00:00Z", "grid": grid},
        {"camera_id": acme.camera["id"], "hour_start": "2026-11-12T12:00:00Z", "grid": [[1, 2], [3, 4]]},
    ])
    assert res["heatmaps"] == 2 and res["skipped"] == 1
    h = acme.client.get(f"/cameras/{acme.camera['id']}/heatmap?{DAY}").json()
    assert h["grid"][2][3] == 10 and h["max"] == 10 and (h["rows"], h["cols"]) == (36, 64)


def test_reference_frame_upload_and_download(acme):
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
    url = f"/cameras/{acme.camera['id']}/reference-frame"
    assert acme.client.get(url).status_code == 404
    push(acme, batch_id="batch-0001", reference_frames=[
        {"camera_id": acme.camera["id"], "jpeg_base64": base64.b64encode(jpeg).decode()}])
    r = acme.client.get(url)
    assert r.content == jpeg and r.headers["content-type"] == "image/jpeg"
    not_jpeg = push(acme, batch_id="batch-0002", reference_frames=[
        {"camera_id": acme.camera["id"], "jpeg_base64": base64.b64encode(b"<html>").decode()}])
    assert not_jpeg["skipped"] == 1 and acme.client.get(url).content == jpeg


def test_zone_validation(acme):
    z = f"/cameras/{acme.camera['id']}/zones"
    assert acme.client.post(z, json={"kind": "area", "name": "a", "points": [[0, 0], [1, 1]]}).status_code == 422
    assert acme.client.post(z, json={"kind": "line", "name": "a", "points": [[0, 0], [1, 1.5]]}).status_code == 422
    assert acme.client.post("/stores", json={"name": "s", "timezone": "Mars/Olympus"}).status_code == 422


def test_camera_reports_when_its_still_was_taken(acme):
    assert acme.client.get(f"/cameras/{acme.camera['id']}").json()["reference_frame_at"] is None
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
    push(acme, batch_id="batch-0001", reference_frames=[
        {"camera_id": acme.camera["id"], "jpeg_base64": base64.b64encode(jpeg).decode()}])
    assert acme.client.get(f"/cameras/{acme.camera['id']}").json()["reference_frame_at"] is not None
