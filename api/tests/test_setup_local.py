from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.models import Camera, Device, Store, User, Zone
from scripts.setup_local import setup


def edge_config(token):
    r = TestClient(app).get("/edge/v1/config", headers={"Authorization": f"Bearer {token}"})
    return r.status_code, r.json()


def test_setup_local_is_repeatable(db):
    first = setup(db, "rtsp://admin:pw@192.168.1.50:554/cam/realmonitor?channel=1&subtype=1", "Asia/Dhaka")
    status, cfg = edge_config(first["token"])
    assert status == 200 and cfg["timezone"] == "Asia/Dhaka"
    assert cfg["cameras"][0]["source"].startswith("rtsp://admin:pw@192.168.1.50")
    assert [z["kind"] for z in cfg["cameras"][0]["zones"]] == ["line", "area"]

    second = setup(db)  # no source given: keeps the stored one
    assert (second["store_id"], second["camera_id"]) == (first["store_id"], first["camera_id"])
    for model, n in ((User, 1), (Store, 1), (Camera, 1), (Device, 1), (Zone, 2)):
        assert db.scalar(select(func.count()).select_from(model)) == n
    assert edge_config(first["token"])[0] == 401          # old token revoked
    status, cfg = edge_config(second["token"])
    assert cfg["cameras"][0]["source"].startswith("rtsp://") and cfg["timezone"] == "Asia/Dhaka"

    third = setup(db, "webcam:0")
    assert edge_config(third["token"])[1]["cameras"][0]["source"] == "webcam:0"

    c = TestClient(app)
    assert c.post("/auth/login", json={"email": first["email"], "password": first["password"]}).status_code == 200


def test_setup_local_resets_the_local_password(db):
    from app.security import hash_password

    setup(db)
    db.scalar(select(User)).password_hash = hash_password("something-else")
    db.commit()
    info = setup(db)
    r = TestClient(app).post("/auth/login", json={"email": info["email"], "password": info["password"]})
    assert r.status_code == 200
