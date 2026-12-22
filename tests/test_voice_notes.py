import media_service


def test_voice_auto_falls_back_to_local(monkeypatch, tmp_path):
    audio = tmp_path / "voice.ogg"
    audio.write_bytes(b"not-real-audio-but-nonempty")

    monkeypatch.setattr(media_service.settings, "voice_transcription_provider", "auto")
    monkeypatch.setattr(media_service.settings, "openai_api_key", "test-key")
    monkeypatch.setattr(media_service.settings, "local_whisper_enabled", True)
    monkeypatch.setattr(
        media_service,
        "_transcribe_openai",
        lambda path: {"ok": False, "text": "", "provider": "openai", "error": "no credits"},
    )
    monkeypatch.setattr(
        media_service,
        "_transcribe_local",
        lambda path: {"ok": True, "text": "بدي اطبع 500 كرت", "provider": "local_whisper", "error": None},
    )

    result = media_service.transcribe_audio(str(audio))
    assert result["ok"] is True
    assert result["provider"] == "local_whisper"
    assert result["fallback_from"] == "openai"
    assert "500" in result["text"]
