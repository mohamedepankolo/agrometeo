from datetime import datetime, timedelta, timezone

from app import notifications
from app.models import Role
from conftest import SAMPLES

PHOTO = (SAMPLES / "alerte1.jpg").read_bytes()


def _now_iso(offset_hours: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=offset_hours)).isoformat()


def _ids(client):
    zones = {z["name"]: z["id"] for z in client.get("/zones").json()}
    types = {t["code"]: t["id"] for t in client.get("/alert-types").json()}
    return zones, types


def _new_report(client, headers, **overrides):
    zones, _ = _ids(client)
    body = {"event_label": "Inondation", "description": "Route principale sous les eaux ce matin.",
           "zone_id": zones["Kaya"], "observed_at": _now_iso()}
    body.update(overrides)
    return client.post("/reports", headers=headers, json=body)


# ------------------------------------------------------------ création, accès
def test_create_report_requires_auth(client):
    assert client.post("/reports", json={"description": "x" * 15, "observed_at": _now_iso()}).status_code == 401


def test_grand_public_cannot_create_report(client, make_user, session):
    make_user(Role.grand_public, email="public@anam.bf")
    h = session.headers("public@anam.bf")
    assert _new_report(client, h).status_code == 403


def test_observer_creates_report_without_photo(client, staff):
    h = staff(Role.observateur)
    r = _new_report(client, h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "nouveau" and body["photo_url"] is None
    assert body["event_label"] == "Inondation" and body["zone"]["name"] == "Kaya"
    assert body["created_by"]["role"] == "observateur"


def test_report_requires_event_type_or_label(client, staff):
    r = _new_report(client, staff(Role.observateur), event_label=None)
    assert r.status_code == 422


def test_report_requires_a_location(client, staff):
    r = _new_report(client, staff(Role.observateur), zone_id=None)
    assert r.status_code == 422
    r2 = _new_report(client, staff(Role.observateur), zone_id=None, location_text="Secteur 4")
    assert r2.status_code == 201
    r3 = _new_report(client, staff(Role.observateur), zone_id=None, latitude=12.5, longitude=-1.3)
    assert r3.status_code == 201


def test_report_observed_at_window(client, staff):
    h = staff(Role.observateur)
    assert _new_report(client, h, observed_at=_now_iso(1)).status_code == 422  # futur
    assert _new_report(client, h, observed_at=_now_iso(-24 * 8)).status_code == 422  # > 7 jours


def test_observer_cannot_see_others_reports(client, make_user, session):
    make_user(Role.observateur, email="obs.a@anam.bf")
    make_user(Role.observateur, email="obs.b@anam.bf")
    ha, hb = session.headers("obs.a@anam.bf"), session.headers("obs.b@anam.bf")
    mine = _new_report(client, ha).json()

    assert client.get(f"/reports/{mine['id']}", headers=hb).status_code == 404
    ids_seen = {r["id"] for r in client.get("/reports", headers=hb).json()["items"]}
    assert mine["id"] not in ids_seen
    ids_seen_a = {r["id"] for r in client.get("/reports", headers=ha).json()["items"]}
    assert mine["id"] in ids_seen_a


def test_staff_sees_all_reports(client, make_user, session, staff):
    make_user(Role.observateur, email="obs.c@anam.bf")
    mine = _new_report(client, session.headers("obs.c@anam.bf")).json()
    ids_seen = {r["id"] for r in client.get("/reports", headers=staff()).json()["items"]}
    assert mine["id"] in ids_seen


# ------------------------------------------------------------ photo
def test_report_photo_upload_and_limits(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]

    ok = client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", PHOTO, "image/jpeg")})
    assert ok.status_code == 200 and ok.json()["photo_url"] is not None

    fake = client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", b"%PDF-fake", "image/jpeg")})
    assert fake.status_code == 415

    too_big = client.put(f"/reports/{rid}/photo", headers=h,
                         files={"file": ("p.jpg", b"\xff\xd8\xff" + b"0" * (6 * 1024 * 1024), "image/jpeg")})
    assert too_big.status_code == 413


def test_report_photo_not_accessible_without_auth(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    photo_url = client.put(f"/reports/{rid}/photo", headers=h,
                           files={"file": ("p.jpg", PHOTO, "image/jpeg")}).json()["photo_url"]
    path = photo_url.split("/media/", 1)[1]
    assert client.get(f"/media/{path}").status_code == 404


def test_report_photo_accessible_by_author_and_staff_only(client, make_user, session, staff):
    make_user(Role.observateur, email="obs.d@anam.bf")
    make_user(Role.observateur, email="obs.e@anam.bf")
    author_h = session.headers("obs.d@anam.bf")
    other_h = session.headers("obs.e@anam.bf")
    rid = _new_report(client, author_h).json()["id"]
    photo_url = client.put(f"/reports/{rid}/photo", headers=author_h,
                           files={"file": ("p.jpg", PHOTO, "image/jpeg")}).json()["photo_url"]
    path = photo_url.split("/media/", 1)[1]

    assert client.get(f"/media/{path}", headers=author_h).status_code == 200
    assert client.get(f"/media/{path}", headers=staff()).status_code == 200
    assert client.get(f"/media/{path}", headers=other_h).status_code == 404


# ------------------------------------------------------------ vérification (review)
def test_observer_cannot_review(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    assert client.post(f"/reports/{rid}/review", headers=h, json={"status": "valide"}).status_code == 403


def test_staff_review_transitions(client, staff):
    rid = _new_report(client, staff(Role.observateur)).json()["id"]
    admin = staff(Role.administrateur)

    r1 = client.post(f"/reports/{rid}/review", headers=admin, json={"status": "en_cours"})
    assert r1.status_code == 200 and r1.json()["status"] == "en_cours"

    r2 = client.post(f"/reports/{rid}/review", headers=admin, json={"status": "valide"})
    assert r2.status_code == 200 and r2.json()["status"] == "valide"

    r3 = client.post(f"/reports/{rid}/review", headers=admin, json={"status": "valide"})
    assert r3.status_code == 409


def test_review_notifies_author(client, make_user, session, staff):
    make_user(Role.observateur, email="obs.f@anam.bf", channels=["email"])
    h = session.headers("obs.f@anam.bf")
    rid = _new_report(client, h).json()["id"]
    notifications.OUTBOX.clear()
    client.post(f"/reports/{rid}/review", headers=staff(), json={"status": "rejete", "review_note": "Doublon"})
    assert any(m["channel"] == "email" and "Doublon" in m["message"] for m in notifications.OUTBOX)


# ------------------------------------------------------------ lien avec une alerte
def test_create_alert_from_report_links_photo_and_report(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", PHOTO, "image/jpeg")})

    admin = staff(Role.administrateur)
    zones, types = _ids(client)
    body = {"alert_type_id": types["inondations"], "level": "orange", "raw_text": "Inondation signalée à Kaya.",
           "zone_ids": [zones["Kaya"]], "source_report_id": rid}
    alert = client.post("/alerts", headers=admin, json=body)
    assert alert.status_code == 201, alert.text
    assert alert.json()["image_url"] is not None
    assert alert.json()["created_by"]["role"] == "administrateur"

    review = client.post(f"/reports/{rid}/review", headers=admin, json={"status": "valide", "alert_id": alert.json()["id"]})
    assert review.status_code == 200 and review.json()["alert_id"] == alert.json()["id"]


# ------------------------------------------------------------ suppression
def test_author_deletes_only_while_nouveau(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    client.post(f"/reports/{rid}/review", headers=staff(), json={"status": "en_cours"})
    assert client.delete(f"/reports/{rid}", headers=h).status_code == 409

    rid2 = _new_report(client, h).json()["id"]
    assert client.delete(f"/reports/{rid2}", headers=h).status_code == 204
    assert client.get(f"/reports/{rid2}", headers=h).status_code == 404


def test_rate_limit_ten_per_hour(client, staff):
    h = staff(Role.observateur)
    for _ in range(10):
        assert _new_report(client, h).status_code == 201
    assert _new_report(client, h).status_code == 429
