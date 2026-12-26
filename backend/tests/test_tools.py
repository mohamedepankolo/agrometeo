def test_translate_requires_permission(client, staff):
    from app.models import Role

    r = client.post("/tools/translate", headers=staff(Role.grand_public), json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 403


def test_translate_text(client, staff):
    r = client.post("/tools/translate", headers=staff(), json={"text": "Bonjour", "target_lang": "mos"})
    assert r.status_code == 200, r.text
    assert r.json() == {"translation": "[mos] Bonjour"}


def test_translate_rejects_empty_text(client, staff):
    r = client.post("/tools/translate", headers=staff(), json={"text": "", "target_lang": "mos"})
    assert r.status_code == 422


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
