from fastapi.testclient import TestClient

from app.main import app
from app.models import Membership, User
from app.security import hash_password
from tests.conftest import signup


def test_signup_login_logout():
    c = signup("a@x-shop.com", "X")
    assert c.get("/auth/me").json()["org_name"] == "X"
    c.post("/auth/logout")
    assert c.get("/auth/me").status_code == 401

    fresh = TestClient(app)
    assert fresh.post("/auth/login", json={"email": "a@x-shop.com", "password": "wrong password"}).status_code == 401
    assert fresh.post("/auth/login", json={"email": "A@X-shop.com", "password": "correct horse"}).status_code == 200
    assert fresh.get("/auth/me").json()["role"] == "owner"


def test_duplicate_email_rejected():
    signup("a@x-shop.com", "X")
    r = TestClient(app).post("/auth/signup", json={"email": "a@x-shop.com", "password": "correct horse", "org_name": "Y"})
    assert r.status_code == 409


def test_anonymous_requests_rejected():
    c = TestClient(app)
    assert c.get("/stores").status_code == 401
    assert c.get("/edge/v1/config").status_code == 401
    assert c.get("/edge/v1/config", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_viewer_can_read_but_not_write(acme, db):
    user = User(email="viewer@acme-shop.com", password_hash=hash_password("correct horse"))
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, org_id=acme.store_org_id(db), role="viewer"))
    db.commit()
    v = TestClient(app)
    assert v.post("/auth/login", json={"email": "viewer@acme-shop.com", "password": "correct horse"}).status_code == 200
    assert len(v.get("/stores").json()) == 1
    assert v.post("/stores", json={"name": "New"}).status_code == 403
    assert v.delete(f"/zones/{acme.line['id']}").status_code == 403
