import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://rv:rv@localhost:5432/retail_vision_test"
)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import models  # noqa: F401
from app.db import Base, SessionLocal, engine
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture(autouse=True)
def clean():
    yield
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            for table in reversed(Base.metadata.sorted_tables):
                conn.execute(table.delete())
        else:
            tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {tables} CASCADE"))


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def signup(email: str, org: str) -> TestClient:
    client = TestClient(app)
    r = client.post("/auth/signup", json={"email": email, "password": "correct horse", "org_name": org})
    assert r.status_code == 201, r.text
    return client


class Tenant:
    """One organisation with a store, camera, three zones and a device."""

    def __init__(self, email: str, org: str):
        self.client = c = signup(email, org)
        self.store = c.post("/stores", json={"name": f"{org} store", "timezone": "UTC"}).json()
        self.camera = c.post(
            f"/stores/{self.store['id']}/cameras",
            json={"name": "Entrance", "rtsp_url": "rtsp://user:pw@10.0.0.5/stream"},
        ).json()
        z = f"/cameras/{self.camera['id']}/zones"
        self.line = c.post(z, json={"kind": "line", "name": "Door", "points": [[0.1, 0.5], [0.9, 0.5]]}).json()
        self.area = c.post(z, json={"kind": "area", "name": "Promo",
                                    "points": [[0.3, 0.3], [0.7, 0.3], [0.7, 0.7]]}).json()
        self.queue = c.post(z, json={"kind": "queue", "name": "Checkout",
                                     "points": [[0.0, 0.6], [0.4, 0.6], [0.4, 1.0]]}).json()
        self.device = c.post(f"/stores/{self.store['id']}/devices", json={"name": "Box 1"}).json()
        self.edge = {"Authorization": f"Bearer {self.device['token']}"}

    def store_org_id(self, db) -> str:
        from app.models import Store

        return db.get(Store, self.store["id"]).org_id


@pytest.fixture
def acme() -> Tenant:
    return Tenant("owner@acme-shop.com", "Acme")


@pytest.fixture
def rival() -> Tenant:
    return Tenant("owner@rival-shop.com", "Rival")
