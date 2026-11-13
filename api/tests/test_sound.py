from datetime import datetime, timedelta, timezone


def rows(t, start, minutes, calls=3, peak=-30.0):
    return [dict(camera_id=t.camera["id"], minute_start=(start + timedelta(minutes=i)).isoformat(),
                 level_avg_db=-50.0, level_peak_db=peak, floor_db=-60.0, loud_s=2.0,
                 calls=calls(i) if callable(calls) else calls) for i in range(minutes)]


def push(t, batch_id, audio):
    r = t.client.post("/edge/v1/metrics", headers=t.edge, json={"batch_id": batch_id, "audio_minutes": audio})
    assert r.status_code == 200, r.text
    return r.json()


def report(t, start, end):
    r = t.client.get(f"/cameras/{t.camera['id']}/sound/report?from={start.isoformat()}&to={end.isoformat()}"
                     .replace("+00:00", "Z"))
    assert r.status_code == 200, r.text
    return r.json()


def test_sound_minutes_and_unusual_noise(acme, rival):
    day = datetime(2026, 11, 12, tzinfo=timezone.utc)
    # four normal days, 10:00-11:00 UTC, about 3 calls a minute
    for d in range(4):
        assert push(acme, f"hist-{d:04d}", rows(acme, day - timedelta(days=4 - d) + timedelta(hours=10), 60))["audio_minutes"] == 60
    # today: normal, then 5 screeching minutes, then a very loud bang, then 40 silent minutes at 11:00? (no baseline there)
    today = rows(acme, day + timedelta(hours=10), 60,
                 calls=lambda i: 40 if 20 <= i < 25 else (0 if i >= 26 else 3),
                 peak=-30.0)
    today[25]["level_peak_db"] = -5.0
    push(acme, "today-0001", today)
    out = report(acme, day, day + timedelta(days=1))
    assert out["has_sound"] and out["baseline_days"] == 4
    assert out["calls"] == 20 * 3 + 5 * 40 + 3
    kinds = [(e["kind"], e["start"][11:16], e["end"][11:16]) for e in out["unusual"]]
    assert ("noisy", "10:20", "10:25") in kinds  # five minutes merged into one event
    assert ("loud", "10:25", "10:26") in kinds
    assert ("quiet", "10:26", "11:00") in kinds
    assert [h["calls"] for h in out["hours"]] == [263]


def test_no_judging_without_history(acme):
    day = datetime(2026, 11, 12, tzinfo=timezone.utc)
    push(acme, "only-0001", rows(acme, day + timedelta(hours=10), 30, calls=50))
    out = report(acme, day, day + timedelta(days=1))
    assert out["unusual"] == [] and out["baseline_days"] == 0


def test_device_cannot_send_sound_for_another_camera(acme, rival):
    day = datetime(2026, 11, 12, 10, tzinfo=timezone.utc)
    bad = rows(rival, day, 1)
    assert push(acme, "bad-00001", bad)["audio_minutes"] == 0
