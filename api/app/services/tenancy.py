"""The only place that decides which rows a caller may touch.

Routers never query tenant-owned tables by id directly; they call these
helpers, which scope every lookup to the caller's organisation and answer
404 (not 403) so that ids from other organisations are indistinguishable
from ids that do not exist.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Cookie, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Bird, Camera, Device, Membership, Store, User, UserSession, Zone
from ..security import token_hash

SESSION_COOKIE = "rv_session"
WRITE_ROLES = {"owner", "admin"}


@dataclass(frozen=True)
class Ctx:
    user: User
    org_id: str
    role: str


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


def get_ctx(
    rv_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> Ctx:
    if not rv_session:
        raise HTTPException(status_code=401, detail="Not signed in")
    row = db.execute(
        select(User, Membership)
        .join(UserSession, UserSession.user_id == User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(
            UserSession.token_hash == token_hash(rv_session),
            UserSession.expires_at > datetime.now(timezone.utc),
        )
        .order_by(Membership.id)
        .limit(1)
    ).first()
    if row is None:
        raise HTTPException(status_code=401, detail="Not signed in")
    user, membership = row
    return Ctx(user=user, org_id=membership.org_id, role=membership.role)


def require_writer(ctx: Ctx = Depends(get_ctx)) -> Ctx:
    if ctx.role not in WRITE_ROLES:
        raise HTTPException(status_code=403, detail="Your role cannot change settings")
    return ctx


def get_device(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Device:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing device token")
    device = db.scalar(
        select(Device).where(Device.token_hash == token_hash(authorization[7:].strip()))
    )
    if device is None:
        raise HTTPException(status_code=401, detail="Unknown device token")
    return device


def store_for(db: Session, ctx: Ctx, store_id: str) -> Store:
    store = db.scalar(select(Store).where(Store.id == store_id, Store.org_id == ctx.org_id))
    if store is None:
        raise _not_found()
    return store


def camera_for(db: Session, ctx: Ctx, camera_id: str) -> Camera:
    camera = db.scalar(
        select(Camera)
        .join(Store, Store.id == Camera.store_id)
        .where(Camera.id == camera_id, Store.org_id == ctx.org_id)
    )
    if camera is None:
        raise _not_found()
    return camera


def zone_for(db: Session, ctx: Ctx, zone_id: str) -> Zone:
    zone = db.scalar(
        select(Zone)
        .join(Camera, Camera.id == Zone.camera_id)
        .join(Store, Store.id == Camera.store_id)
        .where(Zone.id == zone_id, Store.org_id == ctx.org_id)
    )
    if zone is None:
        raise _not_found()
    return zone


def device_for(db: Session, ctx: Ctx, device_id: str) -> Device:
    device = db.scalar(
        select(Device)
        .join(Store, Store.id == Device.store_id)
        .where(Device.id == device_id, Store.org_id == ctx.org_id)
    )
    if device is None:
        raise _not_found()
    return device


def bird_for(db: Session, ctx: Ctx, bird_id: str) -> Bird:
    bird = db.scalar(
        select(Bird)
        .join(Camera, Camera.id == Bird.camera_id)
        .join(Store, Store.id == Camera.store_id)
        .where(Bird.id == bird_id, Store.org_id == ctx.org_id)
    )
    if bird is None:
        raise _not_found()
    return bird
