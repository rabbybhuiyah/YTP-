"""One organisation must never see or change another's data."""
import pytest

ZONE = {"kind": "line", "name": "x", "points": [[0, 0], [1, 1]]}

# (method, path template, json body). Templates are filled with Acme's ids and
# called with Rival's session; every one must answer 404.
ROUTES = [
    ("get", "/stores/{store}", None),
    ("patch", "/stores/{store}", {"name": "hijack"}),
    ("delete", "/stores/{store}", None),
    ("get", "/stores/{store}/cameras", None),
    ("post", "/stores/{store}/cameras", {"name": "spy"}),
    ("get", "/stores/{store}/zones", None),
    ("get", "/stores/{store}/devices", None),
    ("post", "/stores/{store}/devices", {"name": "rogue"}),
    ("get", "/stores/{store}/summary", None),
    ("get", "/stores/{store}/timeseries?metric=in", None),
    ("get", "/cameras/{camera}", None),
    ("patch", "/cameras/{camera}", {"name": "hijack"}),
    ("delete", "/cameras/{camera}", None),
    ("get", "/cameras/{camera}/reference-frame", None),
    ("get", "/cameras/{camera}/zones", None),
    ("post", "/cameras/{camera}/zones", ZONE),
    ("get", "/cameras/{camera}/heatmap", None),
    ("get", "/cameras/{camera}/vision", None),
    ("put", "/cameras/{camera}/vision", {"enabled": True}),
    ("post", "/cameras/{camera}/vision/analyse", None),
    ("get", "/cameras/{camera}/birds", None),
    ("post", "/cameras/{camera}/birds", {"name": "Spy", "profile": [1.0] + [0.0] * 38}),
    ("get", "/cameras/{camera}/birds/report", None),
    ("get", "/cameras/{camera}/sound/report", None),
    ("patch", "/birds/{bird}", {"name": "Hijacked"}),
    ("delete", "/birds/{bird}", None),
    ("patch", "/zones/{zone}", ZONE),
    ("delete", "/zones/{zone}", None),
    ("delete", "/devices/{device}", None),
]


@pytest.mark.parametrize("method,path,body", ROUTES, ids=[f"{m} {p}" for m, p, _ in ROUTES])
def test_other_org_gets_404(acme, rival, method, path, body):
    bird = acme.client.post(f"/cameras/{acme.camera['id']}/birds",
                            json={"name": "Mango", "profile": [1.0] + [0.0] * 38}).json()
    url = path.format(store=acme.store["id"], camera=acme.camera["id"],
                      zone=acme.line["id"], device=acme.device["id"], bird=bird["id"])
    r = rival.client.request(method, url, json=body)
    assert r.status_code == 404, f"{method} {url} -> {r.status_code}"
    # and the owner's own call still works, so the 404 is about tenancy, not a bad route
    assert acme.client.get(f"/stores/{acme.store['id']}").status_code == 200


def test_route_table_covers_every_tenant_route():
    from app.main import app

    scoped = {
        (m.lower(), r.path)
        for r in app.routes
        for m in getattr(r, "methods", [])
        if "{" in getattr(r, "path", "")
    }
    covered = {
        (m, p.split("?")[0].replace("{store}", "{store_id}").replace("{camera}", "{camera_id}")
            .replace("{zone}", "{zone_id}").replace("{device}", "{device_id}").replace("{bird}", "{bird_id}"))
        for m, p, _ in ROUTES
    }
    assert scoped - covered == set()


def test_lists_only_show_own_stores(acme, rival):
    assert [s["name"] for s in rival.client.get("/stores").json()] == ["Rival store"]


def test_timeseries_cannot_filter_by_foreign_zone(acme, rival):
    r = rival.client.get(f"/stores/{rival.store['id']}/timeseries?metric=in&zone_id={acme.line['id']}")
    assert r.status_code == 404


def test_device_cannot_write_to_another_store(acme, rival):
    batch = {
        "batch_id": "batch-0001",
        "buckets": [{"camera_id": acme.camera["id"], "zone_id": acme.line["id"], "metric": "in",
                     "bucket_start": "2026-11-12T10:00:00Z", "value": 99}],
        "heatmaps": [{"camera_id": acme.camera["id"], "hour_start": "2026-11-12T10:00:00Z",
                      "grid": [[1] * 64] * 36}],
    }
    r = rival.client.post("/edge/v1/metrics", json=batch, headers=rival.edge)
    assert r.status_code == 200
    assert r.json()["buckets"] == 0 and r.json()["heatmaps"] == 0 and r.json()["skipped"] == 2
    series = acme.client.get(
        f"/stores/{acme.store['id']}/timeseries?metric=in&from=2026-11-12T00:00:00Z&to=2026-11-13T00:00:00Z"
    ).json()
    assert series["points"] == []
