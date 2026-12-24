import pyotp
from sqlalchemy import func, select

from app import notifications
from app.models import Role
from conftest import PASSWORD


def test_public_user_cannot_access_admin(client, make_user, session):
    make_user(email="a@anam.bf")
    h = session.headers("a@anam.bf")
    assert client.get("/admin/users", headers=h).status_code == 403
    assert client.get("/admin/stats/communes", headers=h).status_code == 403


def test_agent_can_read_but_not_manage(client, make_user, session):
    make_user(Role.agent_anam, email="agent@anam.bf")
    make_user(email="a@anam.bf")
    h = session.headers("agent@anam.bf")
    assert client.get("/admin/users", headers=h).status_code == 200
    assert client.get("/admin/stats/communes", headers=h).status_code == 200
    assert client.post("/admin/users", headers=h, json={"email": "x@anam.bf", "password": PASSWORD, "role": "agent_anam"}).status_code == 403


def test_admin_creates_internal_account(client, make_user, session):
    make_user(Role.administrateur, email="admin@anam.bf")
    h = session.headers("admin@anam.bf")
    r = client.post("/admin/users", headers=h, json={"email": "agent@anam.bf", "password": "MdpInitial123",
                                                      "role": "agent_anam", "full_name": "Agent Kaya", "commune": "Kaya"})
    assert r.status_code == 201
    assert r.json()["role"] == "agent_anam" and r.json()["must_change_password"] is True
    assert client.post("/admin/users", headers=h, json={"email": "agent@anam.bf", "password": "MdpInitial123",
                                                         "role": "agent_anam"}).status_code == 409

    # le nouvel agent doit configurer la 2FA (rôle qui l'exige) ; le drapeau de changement de mot de passe est transmis
    tokens = session.login("agent@anam.bf", "MdpInitial123")
    assert tokens["must_change_password"] is True


def test_admin_creates_account_without_password_sends_provisional_one(client, make_user, session):
    make_user(Role.administrateur, email="admin2@anam.bf")
    h = session.headers("admin2@anam.bf")
    notifications.OUTBOX.clear()

    r = client.post("/admin/users", headers=h,
                    json={"email": "nouvel.agent@anam.bf", "role": "agent_anam", "full_name": "Nouvel Agent"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["credentials_channel"] == "email" and body["must_change_password"] is True

    sent = [m for m in notifications.OUTBOX if m["channel"] == "email" and m["to"] == "nouvel.agent@anam.bf"]
    assert len(sent) == 1
    password = sent[0]["message"].split("Mot de passe provisoire : ")[1].split(".")[0]
    assert len(password) >= 8

    tokens = session.login("nouvel.agent@anam.bf", password)
    assert tokens["must_change_password"] is True


def test_admin_creates_phone_only_account_sends_sms_credentials(client, make_user, session):
    make_user(Role.administrateur, email="admin3@anam.bf")
    h = session.headers("admin3@anam.bf")
    notifications.OUTBOX.clear()

    r = client.post("/admin/users", headers=h, json={"phone": "+22670001122", "role": "observateur"})
    assert r.status_code == 201, r.text
    assert r.json()["credentials_channel"] == "sms"
    assert any(m["channel"] == "sms" and m["to"] == "+22670001122" for m in notifications.OUTBOX)


def test_admin_account_without_contact_requires_explicit_password(client, make_user, session):
    make_user(Role.administrateur, email="admin4@anam.bf")
    h = session.headers("admin4@anam.bf")
    r = client.post("/admin/users", headers=h, json={"username": "obs_local", "role": "observateur"})
    assert r.status_code == 422


def test_admin_role_changes_and_self_protection(client, make_user, session):
    admin = make_user(Role.administrateur, email="admin@anam.bf")
    other = make_user(email="a@anam.bf")
    h = session.headers("admin@anam.bf")

    r = client.patch(f"/admin/users/{other.id}/role", headers=h, json={"role": "responsable_communal"})
    assert r.status_code == 200 and r.json()["role"] == "responsable_communal"
    assert client.patch(f"/admin/users/{admin.id}/role", headers=h, json={"role": "grand_public"}).status_code == 400
    assert client.post(f"/admin/users/{admin.id}/disable", headers=h).status_code == 400
    assert client.patch("/admin/users/inexistant/role", headers=h, json={"role": "agent_anam"}).status_code == 404


def test_disable_user_revokes_sessions(client, make_user, session):
    make_user(Role.administrateur, email="admin@anam.bf")
    victim = make_user(email="a@anam.bf")
    tokens = client.post("/auth/login", json={"identifier": "a@anam.bf", "password": PASSWORD}).json()["tokens"]
    h = session.headers("admin@anam.bf")

    assert client.post(f"/admin/users/{victim.id}/disable", headers=h).json()["status"] == "disabled"
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert client.post("/auth/login", json={"identifier": "a@anam.bf", "password": PASSWORD}).status_code == 403


def test_reset_two_factor(client, make_user, session):
    """Un compte ayant opté pour TOTP (téléphone perdu, etc.) retombe sur le code par e-mail une
    fois sa 2FA réinitialisée par un administrateur -- pas besoin de reconfigurer quoi que ce soit."""
    make_user(Role.administrateur, email="admin@anam.bf")
    agent = make_user(Role.agent_anam, email="agent@anam.bf")
    tokens = session.login("agent@anam.bf")  # code par e-mail (cas par défaut)
    h_agent = {"Authorization": f"Bearer {tokens['access_token']}"}
    secret = client.post("/auth/2fa/setup", headers=h_agent).json()["secret"]
    client.post("/auth/2fa/enable", headers=h_agent, json={"code": pyotp.TOTP(secret).at(session.clock.t)})
    r = client.post("/auth/login", json={"identifier": "agent@anam.bf", "password": PASSWORD}).json()
    assert r["requires_2fa"]

    h = session.headers("admin@anam.bf")  # (envoie aussi un code par e-mail, pour admin@anam.bf)
    outbox_len = len(notifications.OUTBOX)
    assert client.post(f"/admin/users/{agent.id}/reset-2fa", headers=h).status_code == 200
    r = client.post("/auth/login", json={"identifier": "agent@anam.bf", "password": PASSWORD}).json()
    assert r["requires_2fa"]
    assert len(notifications.OUTBOX) == outbox_len + 1  # retombé sur le code par e-mail


def test_user_list_filters_and_commune_stats(client, make_user, session):
    make_user(Role.administrateur, email="admin@anam.bf")
    make_user(email="k1@anam.bf", commune="Kaya")
    make_user(email="k2@anam.bf", commune="Kaya")
    make_user(email="z1@anam.bf", commune="Ziniaré")
    make_user(email="n1@anam.bf")
    h = session.headers("admin@anam.bf")

    assert client.get("/admin/users?commune=Kaya", headers=h).json()["total"] == 2
    assert client.get("/admin/users?role=administrateur", headers=h).json()["total"] == 1
    assert client.get("/admin/users?q=z1", headers=h).json()["items"][0]["email"] == "z1@anam.bf"
    assert client.get("/admin/users?limit=2", headers=h).json()["total"] == 5

    stats = {s["commune"]: s["users"] for s in client.get("/admin/stats/communes", headers=h).json()}
    assert stats["Kaya"] == 2 and stats["Ziniaré"] == 1 and stats["Non renseignée"] == 2  # admin + n1


def test_delete_user_is_blocked_for_self_and_non_admin(client, make_user, session):
    admin = make_user(Role.administrateur, email="admin@anam.bf")
    victim = make_user(email="a@anam.bf")
    h_admin, h_victim = session.headers("admin@anam.bf"), session.headers("a@anam.bf")

    assert client.delete(f"/admin/users/{admin.id}", headers=h_admin).status_code == 400
    assert client.delete(f"/admin/users/{victim.id}", headers=h_victim).status_code == 403
    assert client.delete("/admin/users/inexistant", headers=h_admin).status_code == 404


def test_delete_user_removes_the_account(client, make_user, session):
    make_user(Role.administrateur, email="admin@anam.bf")
    victim = make_user(email="a@anam.bf")
    h = session.headers("admin@anam.bf")

    assert client.delete(f"/admin/users/{victim.id}", headers=h).status_code == 204
    assert client.get(f"/admin/users/{victim.id}", headers=h).status_code == 404


def test_delete_user_removes_own_reports_but_anonymizes_content_he_only_reviewed_or_authored(client, make_user, session, db):
    from app.models_content import Alert, AlertType, Report

    admin = make_user(Role.administrateur, email="admin@anam.bf")
    agent = make_user(Role.agent_anam, email="agent@anam.bf")
    observer = make_user(Role.observateur, email="observateur@anam.bf")
    h = session.headers("admin@anam.bf")

    r = client.post("/reports", headers=session.headers("observateur@anam.bf"),
                    data={"type": "flood", "severity": "moderate", "commune": "Kaya", "description": "Route sous les eaux."})
    assert r.status_code == 201, r.text
    report_id = r.json()["id"]
    assert client.post(f"/reports/{report_id}/review", headers=session.headers("agent@anam.bf"),
                       json={"status": "en_cours"}).status_code == 200

    alert_type = db.scalar(select(AlertType))
    alert = Alert(alert_type_id=alert_type.id, level="jaune", title="Test", raw_text="...", created_by=agent.id)
    db.add(alert)
    db.commit()
    alert_id = alert.id

    # Suppression de l'auteur du signalement : le signalement disparaît avec lui.
    assert client.delete(f"/admin/users/{observer.id}", headers=h).status_code == 204
    assert client.get(f"/reports/{report_id}", headers=h).status_code == 404
    assert db.scalar(select(func.count()).select_from(Report)) == 0

    # Suppression de l'agent : signalement déjà supprimé (peu importe), mais l'alerte qu'il a créée
    # survit, anonymisée (plus d'auteur).
    assert client.delete(f"/admin/users/{agent.id}", headers=h).status_code == 204
    db.expire_all()
    assert db.get(Alert, alert_id).created_by is None
