"""Exercise the worker with installed SDKs and synthetic credentials, offline."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest

pytest.importorskip("livekit.agents")


@pytest.fixture
def worker(monkeypatch):
    from app.config.settings import settings

    for name, value in (
        ("LIVEKIT_URL", "wss://voice.invalid"),
        ("LIVEKIT_API_KEY", "synthetic"),
        ("LIVEKIT_API_SECRET", "synthetic-secret-for-local-tests-only"),
    ):
        monkeypatch.setattr(settings, name, value)
        monkeypatch.setenv(name, value)
    from app.voice import worker
    return worker


@pytest.mark.parametrize("llm,stt", [
    ("livekit", "livekit"), ("groq", "groq"), ("livekit", "groq"), ("groq", "livekit"),
])
def test_session_construction(worker, monkeypatch, llm, stt):
    settings = worker.settings
    for name, value in (
        ("VOICE_SESSION_LLM_PROVIDER", llm), ("VOICE_STT_PROVIDER", stt),
        ("VOICE_SESSION_LLM_MODEL", "test-llm"), ("VOICE_STT_MODEL", "test-stt"),
        ("VOICE_STT_LANGUAGE", "multi"), ("GROQ_API_KEY", "synthetic" if "groq" in {llm, stt} else ""),
    ):
        monkeypatch.setattr(settings, name, value)
    providers = {"livekit": Mock(), "groq": Mock()}
    monkeypatch.setattr(worker, "inference", providers["livekit"])
    monkeypatch.setattr(worker, "groq", providers["groq"])
    for name in ("silero", "authorize_voice_job", "AqlyraVoiceAgent"):
        monkeypatch.setattr(worker, name, Mock())
    monkeypatch.setattr(worker, "SessionLocal", MagicMock())
    session = Mock()
    session.return_value.start = AsyncMock()
    monkeypatch.setattr(worker, "AgentSession", session)
    metadata = json.dumps(dict(user_id=str(uuid4()), conversation_id=str(uuid4()),
                               mode="normal", document_ids=[], auth_epoch=0))
    ctx = SimpleNamespace(job=SimpleNamespace(metadata=metadata), room=object())
    asyncio.run(worker.aqlyra_voice_session(ctx))
    worker.authorize_voice_job.assert_called_once()
    session.return_value.start.assert_awaited_once()
    kwargs = session.call_args.kwargs
    assert kwargs["turn_handling"] == worker.voice_turn_handling_options()
    for provider, component, model in ((llm, "LLM", "test-llm"), (stt, "STT", "test-stt")):
        source = getattr(providers[provider], component)
        source.assert_called_once()
        assert source.call_args.kwargs["model"] == model
        assert ("api_key" in source.call_args.kwargs) == (provider == "groq")
        assert kwargs[component.lower()] is source.return_value
        other = "groq" if provider == "livekit" else "livekit"
        getattr(providers[other], component).assert_not_called()


def test_groq_requires_key_and_respects_language(worker, monkeypatch):
    monkeypatch.setattr(worker.settings, "VOICE_STT_PROVIDER", "groq")
    monkeypatch.setattr(worker.settings, "VOICE_SESSION_LLM_PROVIDER", "groq")
    monkeypatch.setattr(worker.settings, "GROQ_API_KEY", "")
    with pytest.raises(RuntimeError):
        worker._session_stt()
    with pytest.raises(RuntimeError):
        worker._session_llm()
    monkeypatch.setattr(worker.settings, "GROQ_API_KEY", "synthetic")
    monkeypatch.setattr(worker.settings, "VOICE_STT_LANGUAGE", "ja")
    monkeypatch.setattr(worker, "groq", Mock())
    worker._session_stt()
    assert worker.groq.STT.call_args.kwargs["language"] == "ja"
