"""Prepares a single-computer install: one account, one store, one camera, one device.

Safe to run again: it reuses what exists, updates the camera's source if one is
given, and issues a fresh device token (the old one stops working).

    python -m scripts.setup_local

Settings come from the environment so that a camera password never appears on
a command line:
    CAMERA_SOURCE   rtsp://... or webcam:0   (default: keep existing, else webcam:0)
    STORE_TIMEZONE  IANA name                (default: keep existing, else UTC)

Prints one line starting with RV_LOCAL followed by JSON with the login and token.
"""
from __future__ import annotations

import json
import os
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db import IS_SQLITE, SessionLocal, init_db
from app.models import Camera, Device, Membership, Organization, Store, User, Zone
from app.security import encrypt, hash_password, new_token, token_hash

EMAIL, PASSWORD = "owner@retail-vision.dev", "local-password"
DEVICE_NAME = "This computer"
STARTER_ZONES = [
    ("line", "Counting line", [[0.1, 0.5], [0.9, 0.5]]),
    ("area", "Centre area", [[0.25, 0.25], [0.75, 0.25], [0.75, 0.75], [0.25, 0.75]]),
]


def setup(db: Session, camera_source: str | None = None, timezone: str | None = None) -> dict:
    if timezone:
        ZoneInfo(timezone)  # fail early on a bad name

    user = db.scalar(select(User).where(User.email == EMAIL))
    if user is None:
        org = Organization(name="My company")
        user = User(email=EMAIL, password_hash=hash_password(PASSWORD))
        db.add_all([org, user])
        db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
        org_id = org.id
    else:
        # Always reset to the known local password, so the printed login works
        # even if the account was created or changed some other way.
        user.password_hash = hash_password(PASSWORD)
        org_id = db.scalar(select(Membership.org_id).where(Membership.user_id == user.id))

    store = db.scalar(select(Store).where(Store.org_id == org_id).order_by(Store.created_at))
    if store is None:
        store = Store(org_id=org_id, name="My store", timezone=timezone or "UTC")
        db.add(store)
        db.flush()
    elif timezone:
        store.timezone = timezone

    camera = db.scalar(select(Camera).where(Camera.store_id == store.id).order_by(Camera.created_at))
    if camera is None:
        camera = Camera(store_id=store.id, name="Camera 1",
                        rtsp_url_encrypted=encrypt(camera_source or "webcam:0"))
        db.add(camera)
        db.flush()
        for kind, name, points in STARTER_ZONES:
            db.add(Zone(camera_id=camera.id, kind=kind, name=name, points=points, settings={}))
    elif camera_source:
        camera.rtsp_url_encrypted = encrypt(camera_source)

    db.execute(delete(Device).where(Device.store_id == store.id, Device.name == DEVICE_NAME))
    token = new_token("rvd")
    db.add(Device(store_id=store.id, name=DEVICE_NAME, token_hash=token_hash(token)))
    db.commit()
    return {"email": EMAIL, "password": PASSWORD, "token": token,
            "store_id": store.id, "camera_id": camera.id}


def main() -> None:
    if IS_SQLITE:
        init_db()
    with SessionLocal() as db:
        result = setup(db, os.environ.get("CAMERA_SOURCE") or None, os.environ.get("STORE_TIMEZONE") or None)
    print("RV_LOCAL " + json.dumps(result))


if __name__ == "__main__":
    main()
