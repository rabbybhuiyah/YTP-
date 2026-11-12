from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Membership, Organization, User, UserSession
from ..schemas.api import Login, Me, Signup
from ..security import hash_password, new_token, token_hash, verify_password
from ..services.tenancy import SESSION_COOKIE, Ctx, get_ctx

router = APIRouter(prefix="/auth", tags=["auth"])


def _start_session(db: Session, response: Response, user: User) -> None:
    token = new_token("rvs")
    db.add(UserSession(
        token_hash=token_hash(token), user_id=user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.session_days),
    ))
    db.commit()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax", secure=settings.cookie_secure,
        max_age=settings.session_days * 86400, path="/",
    )


def _me(db: Session, ctx: Ctx) -> Me:
    org = db.get(Organization, ctx.org_id)
    return Me(user_id=ctx.user.id, email=ctx.user.email, org_id=org.id, org_name=org.name, role=ctx.role)


@router.post("/signup", response_model=Me, status_code=201)
def signup(body: Signup, response: Response, db: Session = Depends(get_db)):
    org = Organization(name=body.org_name)
    user = User(email=body.email.lower(), password_hash=hash_password(body.password))
    db.add_all([org, user])
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    db.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
    _start_session(db, response, user)
    return Me(user_id=user.id, email=user.email, org_id=org.id, org_name=org.name, role="owner")


@router.post("/login", response_model=Me)
def login(body: Login, response: Response, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(user.password_hash, body.password):
        raise HTTPException(status_code=401, detail="Wrong email or password")
    membership = db.scalar(select(Membership).where(Membership.user_id == user.id).order_by(Membership.id))
    if membership is None:
        raise HTTPException(status_code=403, detail="This account does not belong to an organisation")
    _start_session(db, response, user)
    return _me(db, Ctx(user=user, org_id=membership.org_id, role=membership.role))


@router.post("/logout", status_code=204)
def logout(response: Response, rv_session: str | None = Cookie(default=None), db: Session = Depends(get_db)):
    if rv_session:
        db.execute(delete(UserSession).where(UserSession.token_hash == token_hash(rv_session)))
        db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=Me)
def me(ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return _me(db, ctx)
