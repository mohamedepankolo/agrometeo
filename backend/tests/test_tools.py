def test_translate_and_transcribe_endpoints_removed(client, staff):
    """/tools/translate et /tools/transcribe ont existé un temps puis ont été retirés (besoins
    couverts par du contenu pré-généré, voir media_jobs.py/forecast_jobs.py) : vérifie qu'ils
    restent bien absents plutôt que de laisser une régression silencieuse les faire réapparaître."""
    r = client.post("/tools/translate", headers=staff(), json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 404
    r = client.post("/tools/transcribe", headers=staff(), files={"file": ("audio.wav", b"FAKE-AUDIO", "audio/wav")})
    assert r.status_code == 404


def test_tts_requires_login(client):
    r = client.post("/tools/tts", json={"text": "Ne y kibare"})
    assert r.status_code == 401


def test_tts_any_logged_in_user_can_call(client, staff):
    from app.models import Role

    r = client.post("/tools/tts", headers=staff(Role.grand_public), json={"text": "Ne y kibare"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav"
    assert r.content == b"FAKE-WAV"


def test_tts_rejects_empty_text(client, staff):
    r = client.post("/tools/tts", headers=staff(), json={"text": ""})
    assert r.status_code == 422


def test_tts_reports_upstream_errors(client, staff, monkeypatch):
    from app import module1_bridge

    def boom(text, out_path):
        raise RuntimeError("service indisponible")

    monkeypatch.setattr(module1_bridge, "tts_moore", boom)
    r = client.post("/tools/tts", headers=staff(), json={"text": "Ne y kibare"})
    assert r.status_code == 502
