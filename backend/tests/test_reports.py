from datetime import timedelta

from app import notifications
from app.models import Role
from conftest import SAMPLES

PHOTO = (SAMPLES / "alerte1.jpg").read_bytes()
MP3 = b"ID3" + b"0" * 100  # signature suffisante pour storage.save_upload (pas un vrai MP3 lisible)


def _new_report(client, headers, photos=None, voice_note=None, **overrides):
    data = {"type": "flood", "severity": "moderate", "commune": "Kaya", "description": "Route sous les eaux."}
    data.update(overrides)
    files = [("photos[]", ("p.jpg", p, "image/jpeg")) for p in (photos or [])]
    if voice_note is not None:
        files.append(("voice_note", ("v.mp3", voice_note, "audio/mpeg")))
    return client.post("/reports", headers=headers, data=data, files=files or None)


# ------------------------------------------------------------ création, accès
def test_create_report_requires_auth(client):
    assert client.post("/reports", data={"type": "flood", "severity": "moderate", "commune": "Kaya"}).status_code == 401


def test_grand_public_cannot_create_report(client, make_user, session):
    make_user(Role.grand_public, email="public@anam.bf")
    h = session.headers("public@anam.bf")
    assert _new_report(client, h).status_code == 403


def test_observer_creates_report_without_photo(client, staff):
    h = staff(Role.observateur)
    r = _new_report(client, h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "nouveau" and body["photo_urls"] == [] and body["voice_note_url"] is None
    assert body["type"] == "flood" and body["severity"] == "moderate" and body["commune"] == "Kaya"
    assert body["created_by"]["role"] == "observateur"


def test_report_requires_type_severity_commune(client, staff):
    h = staff(Role.observateur)
    assert _new_report(client, h, commune="").status_code == 422
    assert client.post("/reports", headers=h, data={"severity": "moderate", "commune": "Kaya"}).status_code == 422
    assert client.post("/reports", headers=h, data={"type": "flood", "commune": "Kaya"}).status_code == 422


def test_report_lat_lng_must_come_together(client, staff):
    h = staff(Role.observateur)
    assert _new_report(client, h, latitude="12.5").status_code == 422
    assert _new_report(client, h, latitude="12.5", longitude="-1.3").status_code == 201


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


# ------------------------------------------------------------ photos et message vocal
def test_report_created_with_photos_and_voice_note(client, staff):
    h = staff(Role.observateur)
    r = _new_report(client, h, photos=[PHOTO])
    assert r.status_code == 201, r.text
    assert len(r.json()["photo_urls"]) == 1

    r2 = _new_report(client, h, voice_note=MP3)
    assert r2.status_code == 201, r2.text
    assert r2.json()["voice_note_url"] is not None


def test_new_report_notifies_agents_and_admins_by_email_not_the_reporter(client, staff):
    agent, admin, observer = staff(Role.agent_anam), staff(Role.administrateur), staff(Role.observateur)
    notifications.OUTBOX.clear()

    assert _new_report(client, observer).status_code == 201
    emails = {(m["channel"], m["to"]) for m in notifications.OUTBOX}
    assert emails == {("email", "agent_anam@anam.bf"), ("email", "administrateur@anam.bf")}
    sent = next(m for m in notifications.OUTBOX if m["to"] == "agent_anam@anam.bf")
    assert sent["title"] == "ANAM - nouveau signalement" and "Kaya" in sent["message"]
    assert "http" not in sent["message"]  # BACKOFFICE_BASE_URL non renseigné -- pas de lien cassé


def test_new_report_notification_includes_backoffice_link_when_configured(client, staff):
    from app.config import get_settings

    settings = get_settings()
    settings.backoffice_base_url = "https://backoffice.anam.bf"
    try:
        agent, observer = staff(Role.agent_anam), staff(Role.observateur)
        notifications.OUTBOX.clear()
        rid = _new_report(client, observer).json()["id"]
        sent = next(m for m in notifications.OUTBOX if m["to"] == "agent_anam@anam.bf")
        assert sent["message"].endswith(f"https://backoffice.anam.bf/signalements/{rid}")
    finally:
        settings.backoffice_base_url = ""


def test_report_rejects_too_many_photos(client, staff):
    h = staff(Role.observateur)
    assert _new_report(client, h, photos=[PHOTO, PHOTO, PHOTO, PHOTO]).status_code == 422


def test_report_rejects_bad_voice_note(client, staff):
    h = staff(Role.observateur)
    assert _new_report(client, h, voice_note=b"not-audio-data").status_code == 415


def test_report_photo_upload_and_limits(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]

    ok = client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", PHOTO, "image/jpeg")})
    assert ok.status_code == 200 and len(ok.json()["photo_urls"]) == 1

    fake = client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", b"%PDF-fake", "image/jpeg")})
    assert fake.status_code == 415

    too_big = client.put(f"/reports/{rid}/photo", headers=h,
                         files={"file": ("p.jpg", b"\xff\xd8\xff" + b"0" * (6 * 1024 * 1024), "image/jpeg")})
    assert too_big.status_code == 413


def test_report_photo_caps_at_three(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h, photos=[PHOTO, PHOTO, PHOTO]).json()["id"]
    assert client.put(f"/reports/{rid}/photo", headers=h, files={"file": ("p.jpg", PHOTO, "image/jpeg")}).status_code == 422


def test_report_photo_not_accessible_without_auth(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    photo_url = client.put(f"/reports/{rid}/photo", headers=h,
                           files={"file": ("p.jpg", PHOTO, "image/jpeg")}).json()["photo_urls"][0]
    path = photo_url.split("/media/", 1)[1].split("?", 1)[0]  # sans le lien signé
    assert client.get(f"/media/{path}").status_code == 404


def test_report_photo_accessible_by_author_and_staff_only(client, make_user, session, staff):
    make_user(Role.observateur, email="obs.d@anam.bf")
    make_user(Role.observateur, email="obs.e@anam.bf")
    author_h = session.headers("obs.d@anam.bf")
    other_h = session.headers("obs.e@anam.bf")
    rid = _new_report(client, author_h).json()["id"]
    photo_url = client.put(f"/reports/{rid}/photo", headers=author_h,
                           files={"file": ("p.jpg", PHOTO, "image/jpeg")}).json()["photo_urls"][0]
    path = photo_url.split("/media/", 1)[1].split("?", 1)[0]  # sans le lien signé

    assert client.get(f"/media/{path}", headers=author_h).status_code == 200
    assert client.get(f"/media/{path}", headers=staff()).status_code == 200
    assert client.get(f"/media/{path}", headers=other_h).status_code == 404


def test_report_photo_signed_url_works_without_auth_until_tampered(client, staff):
    h = staff(Role.observateur)
    rid = _new_report(client, h).json()["id"]
    photo_url = client.put(f"/reports/{rid}/photo", headers=h,
                           files={"file": ("p.jpg", PHOTO, "image/jpeg")}).json()["photo_urls"][0]
    media_path = "/media/" + photo_url.split("/media/", 1)[1]

    assert client.get(media_path).status_code == 200  # lien signé : aucune authentification requise

    tampered = media_path.replace("&sig=", "&sig=00")
    assert client.get(tampered).status_code == 404

    expired = media_path.replace("exp=", "exp=1&was_exp=")  # exp dans le passé -> lien expiré
    assert client.get(expired).status_code == 404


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
    rid = _new_report(client, h, photos=[PHOTO]).json()["id"]

    admin = staff(Role.administrateur)
    zones = {z["name"]: z["id"] for z in client.get("/zones").json()}
    types = {t["code"]: t["id"] for t in client.get("/alert-types").json()}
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
