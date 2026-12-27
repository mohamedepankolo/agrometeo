def test_translate_requires_login(client):
    r = client.post("/tools/translate", json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 401


def test_translate_any_logged_in_user_can_call(client, staff):
    # Appele par l'app mobile pour un utilisateur final : pas besoin de content:manage.
    from app.models import Role

    r = client.post("/tools/translate", headers=staff(Role.grand_public), json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 200, r.text
    assert r.json() == {"translation": "[mos] Bonjour"}


def test_translate_text(client, staff):
    r = client.post("/tools/translate", headers=staff(), json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 200, r.text
    assert r.json() == {"translation": "[mos] Bonjour"}


def test_translate_rejects_empty_text(client, staff):
    r = client.post("/tools/translate", headers=staff(), json={"text": "", "target_lang": "mos"})
    assert r.status_code == 422


def test_transcribe_still_requires_permission(client, staff):
    from app.models import Role

    r = client.post("/tools/transcribe", headers=staff(Role.grand_public), files={"file": ("audio.wav", b"FAKE-AUDIO", "audio/wav")})
    assert r.status_code == 403


def test_transcribe_audio(client, staff):
    r = client.post("/tools/transcribe", headers=staff(), files={"file": ("audio.wav", b"FAKE-AUDIO", "audio/wav")})
    assert r.status_code == 200, r.text
    assert r.json() == {"transcription": "[transcription simulee]"}


def test_transcribe_reports_upstream_errors(client, staff, monkeypatch):
    from app import module1_bridge

    def boom(audio_path):
        raise RuntimeError("service indisponible")

    monkeypatch.setattr(module1_bridge, "transcribe_moore", boom)
    r = client.post("/tools/transcribe", headers=staff(), files={"file": ("audio.wav", b"FAKE-AUDIO", "audio/wav")})
    assert r.status_code == 502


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
