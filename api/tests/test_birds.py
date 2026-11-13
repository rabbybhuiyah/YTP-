from datetime import datetime, timedelta, timezone

YELLOW = [0.0] * 39
YELLOW[2 * 3 + 2] = 1.0   # hue bin 2 (yellow-ish), saturated
BLUE = [0.0] * 39
BLUE[7 * 3 + 2] = 1.0
DAY = "from=2026-11-12T00:00:00Z&to=2026-11-13T00:00:00Z"


def add(t, name, profile):
    r = t.client.post(f"/cameras/{t.camera['id']}/birds", json={"name": name, "profile": profile})
    assert r.status_code == 201, r.text
    return r.json()


def minute(t, bird, start, **kw):
    row = dict(bird_id=bird["id"], camera_id=t.camera["id"], minute_start=start, seen_s=60, active_s=0,
               rest_s=60, distance=0, bursts=0, chases=0, chased=0, zones={})
    row.update(kw)
    return row


def push(t, batch_id, minutes):
    r = t.client.post("/edge/v1/metrics", headers=t.edge, json={"batch_id": batch_id, "bird_minutes": minutes})
    assert r.status_code == 200, r.text
    return r.json()


def test_camera_subject_and_bird_profiles_reach_the_agent(acme):
    cam = f"/cameras/{acme.camera['id']}"
    assert acme.client.get(cam).json()["subject"] == "people"
    assert acme.client.patch(cam, json={"name": "Cage", "subject": "birds"}).json()["subject"] == "birds"
    mango = add(acme, "Mango", YELLOW)
    assert mango["colour"].startswith("hsl(")
    cfg = acme.client.get("/edge/v1/config", headers=acme.edge).json()["cameras"][0]
    assert cfg["subject"] == "birds" and cfg["birds"] == [{"id": mango["id"], "name": "Mango", "profile": YELLOW}]
    # renaming keeps the stream address (omitted rtsp_url) and the subject (omitted subject)
    acme.client.patch(cam, json={"name": "Big cage"})
    assert acme.client.get(cam).json()["subject"] == "birds"
    assert acme.client.get("/edge/v1/config", headers=acme.edge).json()["cameras"][0]["source"].startswith("rtsp://")


def test_bird_validation_and_limits(acme):
    url = f"/cameras/{acme.camera['id']}/birds"
    assert acme.client.post(url, json={"name": "X", "profile": [0.5] * 39}).status_code == 422  # not a histogram
    assert acme.client.post(url, json={"name": "X", "profile": [1.0]}).status_code == 422
    add(acme, "Mango", YELLOW)
    assert acme.client.post(url, json={"name": "mango", "profile": BLUE}).status_code == 409  # same name
    kiwi = add(acme, "Kiwi", BLUE)
    assert acme.client.patch(f"/birds/{kiwi['id']}", json={"profile": [2.0] + [0.0] * 38}).status_code == 422
    assert acme.client.patch(f"/birds/{kiwi['id']}", json={"name": "Kiwi Jr", "profile": YELLOW}).json()["name"] == "Kiwi Jr"
    assert acme.client.delete(f"/birds/{kiwi['id']}").status_code == 204
    assert [b["name"] for b in acme.client.get(url).json()] == ["Mango"]


def test_bird_minutes_are_stored_once_and_foreign_birds_are_skipped(acme, rival):
    mango = add(acme, "Mango", YELLOW)
    stranger = add(rival, "Stranger", BLUE)
    rows = [minute(acme, mango, "2026-11-12T10:00:00Z", bursts=3),
            minute(acme, stranger, "2026-11-12T10:00:00Z")]
    rows[1]["camera_id"] = acme.camera["id"]  # a device lying about whose bird it is
    assert push(acme, "batch-0001", rows)["bird_minutes"] == 1
    out = push(acme, "batch-0002", [minute(acme, mango, "2026-11-12T10:00:00Z", bursts=5)])
    assert out["bird_minutes"] == 1
    report = acme.client.get(f"/cameras/{acme.camera['id']}/birds/report?{DAY}").json()
    assert report["birds"][0]["seen_minutes"] == 1.0 and report["birds"][0]["bursts_per_hour"] == 300.0  # 5 in 1 min
    assert rival.client.get(f"/cameras/{rival.camera['id']}/birds/report?{DAY}").json()["birds"][0]["seen_minutes"] == 0


def test_report_ranks_naughty_and_calm(acme):
    mango, kiwi, shy = add(acme, "Mango", YELLOW), add(acme, "Kiwi", BLUE), add(acme, "Shy", [0.0] * 38 + [1.0])
    perch = acme.area  # an area zone of this camera, named "Promo" in the fixture
    rows = []
    start = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)
    for i in range(30):  # 30 minutes each
        ts = (start + timedelta(minutes=i)).isoformat()
        rows.append(minute(acme, mango, ts, active_s=40, rest_s=20, distance=50, bursts=4, chases=1,
                           zones={perch["id"]: 30}))
        rows.append(minute(acme, kiwi, ts, active_s=5, rest_s=55, distance=3, bursts=0, chased=1,
                           zones={perch["id"]: 60}))
    rows.append(minute(acme, shy, start.isoformat()))  # seen 1 minute: not ranked
    push(acme, "batch-0001", rows)
    report = acme.client.get(f"/cameras/{acme.camera['id']}/birds/report?{DAY}").json()
    by = {b["bird"]["name"]: b for b in report["birds"]}
    assert report["most_naughty"] == mango["id"] and report["most_calm"] == kiwi["id"]
    assert by["Mango"]["naughty_score"] == 100.0 and by["Kiwi"]["naughty_score"] < 10
    assert by["Mango"]["bursts_per_hour"] == 240.0 and by["Mango"]["chases_per_hour"] == 60.0
    assert by["Kiwi"]["rest_pct"] > 90 and by["Kiwi"]["calm_score"] > by["Mango"]["calm_score"]
    assert by["Kiwi"]["zones"] == {"Promo": 100.0} and by["Mango"]["zones"] == {"Promo": 50.0}
    assert by["Shy"]["naughty_score"] == 0 and report["birds"][-1]["bird"]["name"] == "Shy"
    assert [h["active_pct"] for h in by["Mango"]["hours"]] == [66.7]


def test_old_sqlite_file_gets_the_new_column(tmp_path):
    import sqlite3

    from sqlalchemy import create_engine, inspect

    import app.db as db_module

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE cameras (id VARCHAR(36) PRIMARY KEY, store_id VARCHAR(36), name VARCHAR(200), "
                "rtsp_url_encrypted VARCHAR(2000), reference_frame BLOB, reference_frame_at DATETIME, created_at DATETIME)")
    con.execute("INSERT INTO cameras (id, store_id, name) VALUES ('c1', 's1', 'Old camera')")
    con.commit()
    con.close()
    original = db_module.engine
    db_module.engine = create_engine(f"sqlite:///{path}")
    try:
        db_module.init_db()
        assert "subject" in {c["name"] for c in inspect(db_module.engine).get_columns("cameras")}
        with db_module.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT subject FROM cameras WHERE id = 'c1'").scalar() == "people"
        db_module.init_db()  # running again is harmless
    finally:
        db_module.engine.dispose()
        db_module.engine = original


def test_rotation_turns_the_zones_with_the_picture(acme):
    cam = f"/cameras/{acme.camera['id']}"
    line = acme.line  # (0.1, 0.5) -> (0.9, 0.5)
    out = acme.client.patch(cam, json={"name": "Cage", "rotation": 180}).json()
    assert out["rotation"] == 180
    zones = {z["id"]: z for z in acme.client.get(f"{cam}/zones").json()}
    assert zones[line["id"]]["points"] == [[0.9, 0.5], [0.1, 0.5]]  # upside down: both ends swap sides
    acme.client.patch(cam, json={"name": "Cage", "rotation": 270})  # one more quarter turn
    zones = {z["id"]: z for z in acme.client.get(f"{cam}/zones").json()}
    assert zones[line["id"]]["points"] == [[0.5, 0.9], [0.5, 0.1]]
    acme.client.patch(cam, json={"name": "Cage", "rotation": 0})  # back to the start
    zones = {z["id"]: z for z in acme.client.get(f"{cam}/zones").json()}
    assert zones[line["id"]]["points"] == [[0.1, 0.5], [0.9, 0.5]]
    assert acme.client.get("/edge/v1/config", headers=acme.edge).json()["cameras"][0]["rotation"] == 0
    assert acme.client.patch(cam, json={"name": "Cage", "rotation": 45}).status_code == 422
