import base64

import pytest

from app.config import settings
from app.services import vision

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


class FakeGoogle:
    def __init__(self, fail: str | None = None):
        self.calls = 0
        self.fail = fail

    def annotate(self, jpeg):
        self.calls += 1
        assert jpeg == JPEG
        if self.fail:
            raise RuntimeError(self.fail)
        return ([{"name": "Shelf", "score": 0.91}, {"name": "Retail", "score": 0.8}],
                [{"name": "Box", "score": 0.7, "box": [0.1, 0.2, 0.3, 0.4]}])


@pytest.fixture
def google():
    fake = FakeGoogle()
    vision.set_annotator(fake)
    yield fake
    vision.set_annotator(None)


def url(t, suffix=""):
    return f"/cameras/{t.camera['id']}/vision{suffix}"


def push_still(t, batch_id):
    r = t.client.post("/edge/v1/metrics", headers=t.edge, json={
        "batch_id": batch_id,
        "reference_frames": [{"camera_id": t.camera["id"], "jpeg_base64": base64.b64encode(JPEG).decode()}],
    })
    assert r.status_code == 200


def test_not_configured_without_a_key(acme):
    vision.set_annotator(None)
    assert settings.google_vision_api_key == ""
    out = acme.client.get(url(acme)).json()
    assert out["configured"] is False and out["enabled"] is False and out["latest"] is None
    acme.client.put(url(acme), json={"enabled": True})
    push_still(acme, "batch-0001")
    assert acme.client.get(url(acme)).json()["latest"] is None
    r = acme.client.post(url(acme, "/analyse"))
    assert r.status_code == 409 and "API key" in r.json()["detail"]


def test_off_by_default_so_nothing_is_sent(acme, google):
    push_still(acme, "batch-0001")
    assert google.calls == 0
    assert acme.client.post(url(acme, "/analyse")).status_code == 409


def test_new_still_is_analysed_once_per_interval(acme, google):
    assert acme.client.put(url(acme), json={"enabled": True}).json()["enabled"] is True
    push_still(acme, "batch-0001")
    push_still(acme, "batch-0002")  # within 15 minutes: skipped
    assert google.calls == 1
    latest = acme.client.get(url(acme)).json()["latest"]
    assert [label["name"] for label in latest["labels"]] == ["Shelf", "Retail"]
    assert latest["objects"][0] == {"name": "Box", "score": 0.7, "box": [0.1, 0.2, 0.3, 0.4]}
    assert latest["error"] is None


def test_analyse_now_ignores_the_interval(acme, google):
    acme.client.put(url(acme), json={"enabled": True})
    assert acme.client.post(url(acme, "/analyse")).status_code == 409  # no still yet
    push_still(acme, "batch-0001")
    assert acme.client.post(url(acme, "/analyse")).status_code == 200
    assert google.calls == 2


def test_google_errors_are_shown_not_raised(acme):
    vision.set_annotator(FakeGoogle(fail="This API method requires billing to be enabled."))
    try:
        acme.client.put(url(acme), json={"enabled": True})
        push_still(acme, "batch-0001")
        latest = acme.client.get(url(acme)).json()["latest"]
        assert "billing" in latest["error"] and latest["labels"] == []
    finally:
        vision.set_annotator(None)


def test_google_response_is_converted(monkeypatch):
    from google.cloud import vision as gv

    response = gv.AnnotateImageResponse(
        label_annotations=[gv.EntityAnnotation(description="Shelf", score=0.912345)],
        localized_object_annotations=[gv.LocalizedObjectAnnotation(
            name="Box", score=0.7, bounding_poly=gv.BoundingPoly(normalized_vertices=[
                gv.NormalizedVertex(x=0.1, y=0.2), gv.NormalizedVertex(x=0.3, y=0.2),
                gv.NormalizedVertex(x=0.3, y=0.4), gv.NormalizedVertex(x=0.1, y=0.4)]))],
    )
    annotator = vision.GoogleAnnotator("dummy-key")
    sent = {}

    def fake_annotate(request):
        sent.update(request)
        return response

    monkeypatch.setattr(annotator._client, "annotate_image", fake_annotate)
    labels, objects = annotator.annotate(JPEG)
    assert sent["image"]["content"] == JPEG
    assert labels == [{"name": "Shelf", "score": 0.912}]
    assert objects == [{"name": "Box", "score": 0.7, "box": [0.1, 0.2, 0.3, 0.4]}]
