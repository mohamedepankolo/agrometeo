from datetime import datetime

from sqlalchemy import select

from app import media_jobs
from app.models_content import Bulletin, Zone
from app.routers.common import find_duplicate_bulletin
from conftest import SAMPLES

DECADAIRE_PDF = (SAMPLES / "Bulletin_today.pdf").read_bytes()
QUOTIDIEN_PDF = (SAMPLES / "Bulletin_quotidien_sample.pdf").read_bytes()
QUOTIDIEN_18H_PDF = (SAMPLES / "Bulletin_quotidien_18h_sample.pdf").read_bytes()  # édition du soir, sans section "observé"
HEBDOMADAIRE_PDF = (SAMPLES / "Bulletin_hebdomadaire_sample.pdf").read_bytes()
MENSUEL_PDF = (SAMPLES / "Bulletin_mensuel_sample.pdf").read_bytes()
VAGUE_CHALEUR_PDF = (SAMPLES / "Bulletin_vague_chaleur_sample.pdf").read_bytes()
AGRO_MENSUEL_PDF = (SAMPLES / "Bulletin_agro_mensuel_sample.pdf").read_bytes()
AGRO_MEDIAS_PDF = (SAMPLES / "Bulletin_agro_medias_sample.pdf").read_bytes()
PREVISIONS_PDF = (SAMPLES / "Bulletin_previsions_saisonnieres_sample.pdf").read_bytes()
PREVISIONS_COMMUNIQUE_PDF = (SAMPLES / "Bulletin_previsions_communique_sample.pdf").read_bytes()


# ------------------------------------------------------------ partenaires
def test_partner_crud(client, staff):
    r = client.post("/partners", headers=staff(), data={"name": "Reclim"})
    assert r.status_code == 201, r.text
    partner = r.json()
    assert partner["name"] == "Reclim" and partner["logo_url"] is None and partner["description"] is None
    assert partner["zones"] == []

    assert client.post("/partners", headers=staff(), data={"name": "Reclim"}).status_code == 409

    listed = client.get("/partners").json()
    assert any(p["id"] == partner["id"] for p in listed)

    r = client.patch(f"/partners/{partner['id']}", headers=staff(), json={"description": "Projet ANAM/Reclim"})
    assert r.status_code == 200 and r.json()["description"] == "Projet ANAM/Reclim"

    assert client.delete(f"/partners/{partner['id']}", headers=staff()).status_code == 204
    assert not any(p["id"] == partner["id"] for p in client.get("/partners").json())


def test_partner_logo_upload(client, staff):
    partner = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()
    assert partner["logo_url"] is None

    photo = (SAMPLES / "alerte1.jpg").read_bytes()
    r = client.put(f"/partners/{partner['id']}/logo", headers=staff(), files={"logo": ("logo.jpg", photo, "image/jpeg")})
    assert r.status_code == 200 and r.json()["logo_url"] is not None

    bad = client.put(f"/partners/{partner['id']}/logo", headers=staff(), files={"logo": ("logo.pdf", b"%PDF-fake", "image/jpeg")})
    assert bad.status_code == 415


def test_partner_zones_assignment(client, staff, db):
    kaya = db.scalar(select(Zone).where(Zone.name == "Kaya"))
    ziniare = db.scalar(select(Zone).where(Zone.name == "Ziniaré"))

    # creation avec zones (plusieurs valeurs du meme champ de formulaire)
    r = client.post("/partners", headers=staff(), data={"name": "Reclim", "zone_ids": [kaya.id, ziniare.id]})
    assert r.status_code == 201, r.text
    partner = r.json()
    assert {z["name"] for z in partner["zones"]} == {"Kaya", "Ziniaré"}

    # une zone peut etre partagee par un second partenaire (pas d'exclusivite)
    r2 = client.post("/partners", headers=staff(), data={"name": "Autre Partenaire", "zone_ids": [kaya.id]})
    assert r2.status_code == 201
    assert {z["name"] for z in r2.json()["zones"]} == {"Kaya"}

    # zone inconnue -> 422, rien de cree
    r3 = client.post("/partners", headers=staff(), data={"name": "Partenaire Invalide", "zone_ids": ["id-inexistant"]})
    assert r3.status_code == 422
    assert not any(p["name"] == "Partenaire Invalide" for p in client.get("/partners").json())

    # remplacement complet de la liste via PATCH
    r4 = client.patch(f"/partners/{partner['id']}", headers=staff(), json={"zone_ids": [ziniare.id]})
    assert r4.status_code == 200
    assert {z["name"] for z in r4.json()["zones"]} == {"Ziniaré"}

    # vider la liste
    r5 = client.patch(f"/partners/{partner['id']}", headers=staff(), json={"zone_ids": []})
    assert r5.status_code == 200 and r5.json()["zones"] == []

    # absence du champ zone_ids -> inchange
    r6 = client.patch(f"/partners/{partner['id']}", headers=staff(), json={"description": "sans toucher aux zones"})
    assert r6.status_code == 200 and r6.json()["zones"] == []


# ------------------------------------------------------------ type/partenaire sur POST /bulletins
def test_bulletin_types_endpoint_lists_manual_types(client):
    types_ = {t["slug"] for t in client.get("/bulletins/types").json()}
    assert types_ == {"bulletin-quotidien", "bulletin-agrometeologique-decadaire",
                      "bulletin-hebdomadaire", "bulletin-mensuel", "bulletin-clima-sante"}


def test_bulletin_wrong_type_for_content_is_rejected(client, staff):
    """Un PDF décadaire envoyé avec bulletin_type=quotidien (mauvaise sélection) -> 422, rien de créé."""
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", DECADAIRE_PDF, "application/pdf")},
                    data={"bulletin_type": "bulletin-quotidien"})
    assert r.status_code == 422
    assert client.get("/bulletins?status=all", headers=staff()).json()["total"] == 0


def test_bulletin_defaults_to_quotidien_and_general_partner(client, staff):
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", QUOTIDIEN_PDF, "application/pdf")})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["bulletin_type"] == "bulletin-quotidien"
    assert b["partner_id"] is None and b["partner_name"] is None
    assert b["parsed"]["observed"] and b["parsed"]["forecast"]

    media_jobs.wait_idle()
    full = client.get(f"/bulletins/{b['id']}", headers=staff()).json()
    assert full["media"]["status"] == "ready"


def test_bulletin_manual_upload_rejects_duplicate_of_existing_date(client, staff):
    """Même PDF (même type/date) déjà publié -- ex. arrivé via le scraper ou le dossier local
    partagé -- avant que quelqu'un l'uploade aussi manuellement au back-office : refusé (409),
    pas de doublon créé."""
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", QUOTIDIEN_PDF, "application/pdf")})
    assert r.status_code == 201, r.text

    dup = client.post("/bulletins", headers=staff(), files={"file": ("b2.pdf", QUOTIDIEN_PDF, "application/pdf")})
    assert dup.status_code == 409, dup.text

    assert client.get("/bulletins?status=all", headers=staff()).json()["total"] == 1


def test_bulletin_with_partner(client, staff):
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", DECADAIRE_PDF, "application/pdf")},
                    data={"bulletin_type": "bulletin-agrometeologique-decadaire", "partner_id": partner_id})
    assert r.status_code == 201, r.text
    assert r.json()["partner_id"] == partner_id and r.json()["partner_name"] == "Reclim"
    assert r.json()["title"].startswith("Bulletin spécifique Reclim")


def test_bulletin_manual_upload_general_and_partner_coexist_same_date(client, staff):
    """Le garde-fou anti-doublon (même type/date, voir find_duplicate_bulletin) est scopé par
    partenaire : un bulletin général et un bulletin partenaire (ex. RECLIM) pour la même date ne se
    confondent jamais, quel que soit l'ordre d'arrivée (upload manuel au back-office)."""
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]

    general = client.post("/bulletins", headers=staff(), files={"file": ("b1.pdf", DECADAIRE_PDF, "application/pdf")},
                          data={"bulletin_type": "bulletin-agrometeologique-decadaire"})
    assert general.status_code == 201, general.text
    specific = client.post("/bulletins", headers=staff(), files={"file": ("b2.pdf", DECADAIRE_PDF, "application/pdf")},
                           data={"bulletin_type": "bulletin-agrometeologique-decadaire", "partner_id": partner_id})
    assert specific.status_code == 201, specific.text
    assert general.json()["id"] != specific.json()["id"]
    assert general.json()["partner_id"] is None and specific.json()["partner_id"] == partner_id

    listed = client.get("/bulletins?status=all", headers=staff()).json()
    assert listed["total"] == 2

    # ordre inverse (un autre partenaire et un autre type, pour un garde-fou vierge) : symétrique.
    partner2_id = client.post("/partners", headers=staff(), data={"name": "Autre"}).json()["id"]
    specific2 = client.post("/bulletins", headers=staff(), files={"file": ("b3.pdf", QUOTIDIEN_PDF, "application/pdf")},
                            data={"partner_id": partner2_id})
    assert specific2.status_code == 201, specific2.text
    general2 = client.post("/bulletins", headers=staff(), files={"file": ("b4.pdf", QUOTIDIEN_PDF, "application/pdf")})
    assert general2.status_code == 201, general2.text
    assert specific2.json()["id"] != general2.json()["id"]
    assert specific2.json()["partner_id"] == partner2_id and general2.json()["partner_id"] is None


def test_bulletin_list_filters_by_partner(client, staff):
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]
    client.post("/bulletins", headers=staff(), files={"file": ("b1.pdf", DECADAIRE_PDF, "application/pdf")},
               data={"bulletin_type": "bulletin-agrometeologique-decadaire", "partner_id": partner_id})
    client.post("/bulletins", headers=staff(), files={"file": ("b2.pdf", QUOTIDIEN_PDF, "application/pdf")})

    only_reclim = client.get("/bulletins", params={"status": "all", "partner_id": partner_id}, headers=staff()).json()
    assert only_reclim["total"] == 1 and only_reclim["items"][0]["partner_id"] == partner_id

    all_ = client.get("/bulletins", params={"status": "all"}, headers=staff()).json()
    assert all_["total"] == 2


def test_bulletin_quotidien_18h_edition_accepted_without_observed_section(client, staff):
    """Édition du soir (pas de section "temps des dernières 24 heures", juste la prévision) : un
    vrai 2e bulletin du jour, pas un doublon -- voir backend/app/scraping/parsers/quotidien.py."""
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", QUOTIDIEN_18H_PDF, "application/pdf")})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["bulletin_type"] == "bulletin-quotidien"
    assert b["parsed"]["observed"] == "" and b["parsed"]["forecast"]


def test_bulletin_unknown_partner_rejected(client, staff):
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", QUOTIDIEN_PDF, "application/pdf")},
                    data={"partner_id": "not-a-real-id"})
    assert r.status_code == 422


def test_bulletin_hebdomadaire_type_accepted_with_matching_content(client, staff):
    r = client.post("/bulletins", headers=staff(), files={"file": ("b.pdf", HEBDOMADAIRE_PDF, "application/pdf")},
                    data={"bulletin_type": "bulletin-hebdomadaire"})
    assert r.status_code == 201, r.text
    assert r.json()["bulletin_type"] == "bulletin-hebdomadaire"


# ------------------------------------------------------------ scraper (POST /external-documents/ingest)
def _ingest(client, staff, *, source_type, content, source_url="https://meteoburkina.bf/x/", title="Bulletin",
           partner_id=None):
    data = {"source_type": source_type, "source_url": source_url, "title": title}
    if partner_id:
        data["partner_id"] = partner_id
    return client.post("/external-documents/ingest", headers=staff(),
                       files={"file": ("doc.pdf", content, "application/pdf")}, data=data)


def test_ingest_speakable_type_promotes_a_bulletin(client, staff):
    r = _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF)
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["status"] == "promoted" and doc["promoted_bulletin_id"]

    bulletin = client.get(f"/bulletins/{doc['promoted_bulletin_id']}").json()
    assert bulletin["status"] == "published"  # publication automatique, pas de brouillon
    assert bulletin["bulletin_type"] == "bulletin-quotidien"
    assert bulletin["partner_id"] is None


def test_ingest_speakable_type_triggers_broadcast_like_manual_publish(client, staff):
    """Même diffusion (push/email/WhatsApp, selon `diffusion.auto_broadcast`/`diffusion.channels`)
    qu'un bulletin publié manuellement au back-office avec `broadcast=True` -- voir publish_bulletin
    dans app/routers/bulletins.py. Pas de SMS pour les bulletins (réservé aux alertes, payant).
    La diffusion n'est déclenchée qu'une fois la génération média terminée (voir
    media_jobs.run_bulletin_media/on_done) : sans ça, un destinataire en anglais/mooré recevrait un
    e-mail vide (`bulletin.texts` pas encore rempli) -- d'où le `wait_idle()` ici, nécessaire
    seulement depuis ce correctif (avant, la diffusion partait avant même la génération)."""
    r = _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF)
    assert r.status_code == 201, r.text
    bulletin_id = r.json()["promoted_bulletin_id"]
    media_jobs.wait_idle()

    broadcasts = client.get("/backoffice/broadcasts", headers=staff(),
                            params={"content_type": "bulletin", "content_id": bulletin_id}).json()
    assert broadcasts["total"] == 1
    b = broadcasts["items"][0]
    assert b["trigger"] == "auto" and b["status"] == "done"


def test_ingest_dedup_by_source_url(client, staff):
    url = "https://meteoburkina.bf/produits/bulletin-quotidien/même-bulletin/"
    assert _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url=url).status_code == 201
    assert _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url=url).status_code == 409


def test_ingest_dedup_across_different_source_url_reuses_existing_bulletin(client, staff):
    """Même contenu (même type/date) arrivé par un autre canal -- ex. scraper web puis dossier local
    partagé sur CITADEL, source_url différent dans chaque cas -- ne doit pas publier un 2e bulletin :
    le nouveau document est quand même tracé (pas de 409), mais pointe vers le bulletin existant."""
    first = _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url="https://x/canal-a")
    assert first.status_code == 201, first.text
    bulletin_id = first.json()["promoted_bulletin_id"]

    second = _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url="https://x/canal-b")
    assert second.status_code == 201, second.text
    doc = second.json()
    assert doc["status"] == "promoted" and doc["promoted_bulletin_id"] == bulletin_id

    assert client.get("/bulletins?status=all", headers=staff()).json()["total"] == 1


def test_ingest_with_partner_tags_the_bulletin(client, staff):
    """Bulletin "spécifique" partenaire (ex. RECLIM) déposé localement sur le serveur (voir
    backend/scripts/auto_watch_local_bulletins.py, dossier specifiques/<partenaire>/) -- même
    format que le décadaire (parsed via le pipeline RECLIM, voir parsers/decadaire.py), mais
    rattaché à un partenaire plutôt qu'un bulletin "Général"."""
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]
    r = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
               partner_id=partner_id)
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["partner_id"] == partner_id
    bulletin = client.get(f"/bulletins/{doc['promoted_bulletin_id']}").json()
    assert bulletin["partner_id"] == partner_id and bulletin["partner_name"] == "Reclim"
    assert bulletin["title"].startswith("Bulletin spécifique Reclim")


def test_ingest_unknown_partner_rejected(client, staff):
    r = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
               partner_id="not-a-real-id")
    assert r.status_code == 422


def test_ingest_dedup_is_scoped_by_partner(client, staff):
    """Le même jour, le décadaire public (sans partenaire) et un bulletin spécifique RECLIM (même
    type, même date) sont deux documents distincts -- la détection de doublon ne doit pas confondre
    l'un avec l'autre (voir find_duplicate_bulletin, scopé par partner_id)."""
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]

    general = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
                      source_url="https://x/general")
    assert general.status_code == 201, general.text

    specific = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
                       source_url="https://x/specifique-reclim", partner_id=partner_id)
    assert specific.status_code == 201, specific.text
    assert specific.json()["promoted_bulletin_id"] != general.json()["promoted_bulletin_id"]

    # Un 2e dépôt du même bulletin RECLIM (autre canal, même partenaire) doit, lui, être reconnu
    # comme doublon et pointer vers le bulletin RECLIM déjà créé -- pas vers le bulletin général.
    specific_again = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
                             source_url="https://x/specifique-reclim-bis", partner_id=partner_id)
    assert specific_again.status_code == 201, specific_again.text
    assert specific_again.json()["promoted_bulletin_id"] == specific.json()["promoted_bulletin_id"]

    assert client.get("/bulletins?status=all", headers=staff()).json()["total"] == 2


def test_ingest_dedup_is_scoped_by_partner_reverse_order(client, staff):
    """Même garde-fou que test_ingest_dedup_is_scoped_by_partner, mais avec le bulletin partenaire
    arrivé en premier et le général ensuite : le résultat ne doit pas dépendre de l'ordre d'arrivée
    des deux canaux."""
    partner_id = client.post("/partners", headers=staff(), data={"name": "Reclim"}).json()["id"]

    specific = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
                       source_url="https://x/specifique-reclim-premier", partner_id=partner_id)
    assert specific.status_code == 201, specific.text

    general = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
                      source_url="https://x/general-ensuite")
    assert general.status_code == 201, general.text
    assert general.json()["promoted_bulletin_id"] != specific.json()["promoted_bulletin_id"]
    assert client.get("/bulletins?status=all", headers=staff()).json()["total"] == 2


def test_duplicate_guard_treats_decadaire_and_agro_medias_as_equivalent(db):
    """Le bulletin décadaire déposé sur le dossier local partagé CITADEL est étiqueté
    bulletin-agrometeo-pour-les-medias (format réel différent du scraper web), mais désigne le même
    document ANAM qu'un bulletin-agrometeologique-decadaire de même date -- voir
    scraping.types.EQUIVALENT_TYPE_GROUPS. Test unitaire direct (pas de PDF : les deux parseurs
    réels rejettent le format de l'autre, un scénario bout-en-bout n'est donc pas réalisable ici)."""
    issued_at = datetime(2026, 12, 10)
    existing = Bulletin(title="BAD42", bulletin_type="bulletin-agrometeologique-decadaire", issued_at=issued_at)
    db.add(existing)
    db.commit()

    duplicate = find_duplicate_bulletin(db, "bulletin-agrometeo-pour-les-medias", None, issued_at)
    assert duplicate is not None and duplicate.id == existing.id

    # types vraiment différents (pas dans le même groupe d'équivalence) : pas de faux positif
    assert find_duplicate_bulletin(db, "bulletin-quotidien", None, issued_at) is None


def test_ingest_each_newly_implemented_speakable_type_promotes_a_bulletin(client, staff):
    cases = [
        ("bulletin-hebdomadaire", HEBDOMADAIRE_PDF),
        ("bulletin-mensuel", MENSUEL_PDF),
        ("bulletin-clima-sante", VAGUE_CHALEUR_PDF),
        ("bulletin-agrometeorologique-mensuel", AGRO_MENSUEL_PDF),
        ("bulletin-agrometeo-pour-les-medias", AGRO_MEDIAS_PDF),
        ("bulletin-de-previsions-saisonnieres", PREVISIONS_PDF),
    ]
    for i, (slug, content) in enumerate(cases):
        r = _ingest(client, staff, source_type=slug, content=content, source_url=f"https://x/newtype/{i}")
        assert r.status_code == 201, f"{slug}: {r.text}"
        doc = r.json()
        assert doc["status"] == "promoted" and doc["promoted_bulletin_id"], f"{slug}: {doc}"
        bulletin = client.get(f"/bulletins/{doc['promoted_bulletin_id']}").json()
        assert bulletin["bulletin_type"] == slug
        assert bulletin["status"] == "published"


def test_ingest_previsions_saisonnieres_rejects_regional_communique_format(client, staff):
    # Ce type publie deux formats bien différents sur le site (voir previsions_saisonnieres.py) :
    # le bulletin général (sections numérotées, géré) et des "communiqués" régionaux (une page de
    # couverture quasi sans texte) qui ne le sont pas -- doivent être rejetés, pas mal interprétés.
    r = _ingest(client, staff, source_type="bulletin-de-previsions-saisonnieres",
               content=PREVISIONS_COMMUNIQUE_PDF, source_url="https://x/communique")
    assert r.status_code == 201, r.text  # ingéré (pas d'erreur HTTP) mais écarté en interne
    doc = r.json()
    assert doc["status"] == "failed" and doc["promoted_bulletin_id"] is None


def test_ingest_report_type_does_not_create_bulletin(client, staff):
    # type "rapport" : pas de narration/audio/vidéo attendue, juste du texte brut suffisamment long
    long_text_pdf = QUOTIDIEN_PDF  # texte réel, > 50 caractères une fois extrait : suffit pour ce garde-fou
    r = _ingest(client, staff, source_type="climat-du-burkina-faso", content=long_text_pdf)
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["status"] == "new" and doc["promoted_bulletin_id"] is None
    assert doc["parsed"]["body"]


def test_ingest_guard_rejects_test_titles(client, staff):
    r = _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF,
               title="test bug")
    assert r.status_code == 201, r.text  # ingéré (pas d'erreur HTTP) mais écarté en interne
    doc = r.json()
    assert doc["status"] == "failed"
    # jamais exposé publiquement
    assert client.get("/external-documents").json()["total"] == 0
    assert client.get(f"/external-documents/{doc['id']}").status_code == 404


def test_external_documents_list_and_filter(client, staff):
    _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url="https://x/1")
    _ingest(client, staff, source_type="bulletin-agrometeologique-decadaire", content=DECADAIRE_PDF, source_url="https://x/2")

    all_docs = client.get("/external-documents").json()
    assert all_docs["total"] == 2
    only_quotidien = client.get("/external-documents", params={"source_type": "bulletin-quotidien"}).json()
    assert only_quotidien["total"] == 1 and only_quotidien["items"][0]["source_type"] == "bulletin-quotidien"


def test_latest_source_url_for_cron_script(client, staff):
    assert client.get("/external-documents/latest", headers=staff(),
                      params={"source_type": "bulletin-quotidien"}).json() is None
    url = "https://meteoburkina.bf/produits/bulletin-quotidien/un-bulletin/"
    _ingest(client, staff, source_type="bulletin-quotidien", content=QUOTIDIEN_PDF, source_url=url)
    assert client.get("/external-documents/latest", headers=staff(),
                      params={"source_type": "bulletin-quotidien"}).json() == url
