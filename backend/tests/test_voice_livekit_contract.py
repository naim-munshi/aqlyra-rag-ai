"""Offline security and functional contract checks for LiveKit voice sessions.

These do not prove real WebRTC/STT/TTS availability: a separately deployed
aqlyra-voice worker, actual provider credentials and a browser are required.
"""
import base64
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.config.settings import settings
from app.services import voice_session_service as voice


def _configure(monkeypatch):
    monkeypatch.setattr(settings, "LIVEKIT_URL", "wss://voice.test.invalid")
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", "voice-test-key")
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", "voice-test-secret-do-not-use")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "VOICE_STT_PROVIDER", "livekit")
    monkeypatch.setattr(settings, "VOICE_STT_MODEL", "deepgram/nova-3")
    monkeypatch.setattr(settings, "VOICE_STT_LANGUAGE", "multi")
    monkeypatch.setattr(settings, "VOICE_SESSION_LLM_PROVIDER", "livekit")
    monkeypatch.setattr(settings, "VOICE_SESSION_LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "VOICE_TTS_MODEL", "cartesia/sonic-3")
    monkeypatch.setattr(settings, "VOICE_TTS_VOICE", "test-tts-voice")
    monkeypatch.setattr(settings, "VOICE_AGENT_NAME", "aqlyra-voice")
    monkeypatch.setattr(settings, "VOICE_AGENT_READY", True)
    # Offline contract tests must never dispatch a real billable job.
    monkeypatch.setattr(voice, "_dispatch_voice_agent", lambda **_: None)


def test_voice_turn_handling_policy_is_dependency_free_and_allows_vad_barge_in():
    from app.voice.turn_handling import voice_turn_handling_options

    options = voice_turn_handling_options()
    assert options == {
        "turn_detection": "vad",
        "interruption": {
            "enabled": True,
            "mode": "vad",
            "min_duration": 0.3,
            "min_words": 1,
            "false_interruption_timeout": 1.5,
            "resume_false_interruption": True,
        },
        "preemptive_generation": {
            "enabled": False,
        },
    }
    # This regression test intentionally imports no livekit.agents module;
    # that runtime package is installed only in the separate voice worker.


def _jwt_claims(token: str) -> dict:
    parts = token.split(".")
    assert len(parts) == 3
    encoded = parts[1] + "=" * (-len(parts[1]) % 4)
    return json.loads(base64.urlsafe_b64decode(encoded))


@pytest.mark.parametrize(
    "missing", [
        "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET",
        "VOICE_STT_MODEL", "VOICE_STT_LANGUAGE", "VOICE_TTS_MODEL",
        "VOICE_TTS_VOICE",
    ]
)
def test_missing_voice_provider_credentials_fail_closed(monkeypatch, missing):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, missing, "")

    with pytest.raises(voice.VoiceConfigurationError, match="not configured"):
        voice._require_voice_configuration()


def test_explicit_worker_acceptance_required_before_tokens(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "VOICE_AGENT_READY", False)
    assert voice.voice_is_ready() is False
    with pytest.raises(voice.VoiceConfigurationError, match="not configured"):
        voice._require_voice_configuration()


def test_authenticated_voice_status_never_exposes_secrets(client, monkeypatch):
    monkeypatch.setattr(settings, "VOICE_AGENT_READY", False)
    response = client.get("/api/v1/voice/status")
    assert response.status_code == 401
    assert "participant_token" not in response.text


def test_missing_worker_agent_name_fails_closed(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "VOICE_AGENT_NAME", "")

    with pytest.raises(voice.VoiceConfigurationError, match="VOICE_AGENT_NAME"):
        voice._require_voice_configuration()


def test_voice_room_token_is_user_scoped_and_dispatches_named_worker(monkeypatch):
    _configure(monkeypatch)
    owner_id = uuid4()
    conversation_id = uuid4()
    user = SimpleNamespace(id=owner_id, username="voice-owner", auth_epoch=7)
    conversation = SimpleNamespace(id=conversation_id, mode="knowledge")
    documents = (str(uuid4()), str(uuid4()))
    observed = {}

    def resolve(**kwargs):
        observed["resolved_owner"] = kwargs["user"].id
        observed["mode"] = kwargs["mode"]
        return conversation

    def validate(**kwargs):
        observed["documents_owner"] = kwargs["user"].id
        observed["documents"] = kwargs["document_ids"]

    monkeypatch.setattr(voice, "_resolve_conversation", resolve)
    monkeypatch.setattr(voice, "_validate_documents", validate)

    dispatched = {}
    monkeypatch.setattr(
        voice, "_dispatch_voice_agent", lambda **kwargs: dispatched.update(kwargs)
    )
    result = voice.create_voice_session(
        db=object(), user=user, mode="knowledge",
        conversation_id=str(conversation_id), title="Voice session",
        document_ids=documents,
    )
    claims = _jwt_claims(result.participant_token)
    # Joining authority lasts 10 minutes, not the SDK's multi-hour default.
    assert 0 < claims["exp"] - int(time.time()) <= 610
    grant = claims["video"]
    assert result.server_url == "wss://voice.test.invalid"
    assert result.mode == "knowledge"
    assert result.conversation_id == str(conversation_id)
    assert result.room_name.startswith("aqlyra-voice-")
    assert str(owner_id) not in result.room_name
    assert str(conversation_id) not in result.room_name
    assert grant["roomJoin"] is True
    assert grant["room"] == result.room_name
    assert grant["canSubscribe"] is True
    assert grant["canPublish"] is True
    assert grant["canPublishSources"] == ["microphone"]
    assert grant["canPublishData"] is False
    assert grant["canUpdateOwnMetadata"] is False
    assert claims["sub"].startswith("voice-")
    assert str(owner_id) not in claims["sub"]
    assert claims.get("metadata") in (None, "")
    assert claims.get("name") == "Aqlyra Voice"
    assert observed == {
        "resolved_owner": owner_id,
        "mode": "knowledge",
        "documents_owner": owner_id,
        "documents": documents,
    }

    metadata = {
        "user_id": str(owner_id),
        "auth_epoch": 7,
        "conversation_id": str(conversation_id),
        "mode": "knowledge",
        "document_ids": list(documents),
    }
    assert metadata == {
        "user_id": str(owner_id),
        "auth_epoch": 7,
        "conversation_id": str(conversation_id),
        "mode": "knowledge",
        "document_ids": list(documents),
    }
    # Server-side explicit dispatch must not be duplicated by JWT room config.
    assert claims.get("roomConfig") in (None, {})
    assert dispatched["room_name"] == result.room_name
    assert json.loads(dispatched["metadata"]) == metadata
    assert "voice-test-secret-do-not-use" not in result.participant_token


def test_foreign_or_unready_document_rejection_stops_token_issue(monkeypatch):
    _configure(monkeypatch)
    user = SimpleNamespace(id=uuid4(), username="voice-owner")
    conversation = SimpleNamespace(id=uuid4(), mode="knowledge")
    monkeypatch.setattr(
        voice, "_resolve_conversation", lambda **_: conversation,
    )

    def deny(**_):
        raise voice.VoiceDocumentValidationError(
            "One or more selected documents are not available"
        )

    monkeypatch.setattr(voice, "_validate_documents", deny)
    with pytest.raises(voice.VoiceDocumentValidationError):
        voice.create_voice_session(
            db=object(), user=user, mode="knowledge",
            conversation_id=str(conversation.id), title="Voice",
            document_ids=(str(uuid4()),),
        )


def test_anonymous_browser_cannot_request_voice_room(client):
    response = client.post(
        "/api/v1/voice/session",
        json={"mode": "normal", "document_ids": []},
    )
    assert response.status_code == 401
    assert "participant_token" not in response.text

@pytest.mark.parametrize("provider_setting", [
    "VOICE_STT_PROVIDER", "VOICE_SESSION_LLM_PROVIDER", "LLM_PROVIDER",
])
def test_explicit_groq_provider_still_requires_key(monkeypatch, provider_setting):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, provider_setting, "groq")
    with pytest.raises(voice.VoiceConfigurationError, match="not configured"):
        voice._require_voice_configuration()


def test_livekit_readiness_diagnostics_never_return_secret_values(monkeypatch):
    _configure(monkeypatch)
    secret = "ultra-private-synthetic-token-not-for-logs"
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", secret)
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", "")
    missing = voice.missing_voice_configuration_keys()
    assert "LIVEKIT_API_KEY" in missing
    assert "LIVEKIT_API_SECRET" not in missing
    assert secret not in str(missing)
    assert not voice.voice_is_ready()


def test_livekit_readiness_diagnostics_require_feature_gate(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "VOICE_AGENT_READY", False)
    assert "VOICE_AGENT_READY" in voice.missing_voice_configuration_keys()
    assert not voice.voice_is_ready()


def test_livekit_readiness_diagnostics_valid_configuration(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "LIVEKIT_URL", "wss://aqlyra-whhfocpe.livekit.cloud/")
    assert voice.missing_voice_configuration_keys() == ()
    assert voice.voice_is_ready()


def test_explicit_voice_dispatch_targets_configured_worker_once(monkeypatch):
    import asyncio

    _configure(monkeypatch)
    seen = {"dispatches": 0, "closed": 0, "room_creations": 0, "order": []}

    class FakeRoom:
        async def create_room(self, request):
            seen["room_creations"] += 1
            seen["order"].append("room_create")
            seen["room_name"] = request.name
            seen["empty_timeout"] = request.empty_timeout

    class FakeDispatch:
        async def create_dispatch(self, request):
            seen["dispatches"] += 1
            seen["order"].append("agent_dispatch")
            seen["agent_name"] = request.agent_name
            seen["room"] = request.room
            seen["metadata"] = request.metadata

    class FakeLiveKitAPI:
        def __init__(self, *, url, api_key, api_secret):
            seen["url"] = url
            seen["key"] = api_key
            seen["secret"] = api_secret
            self.room = FakeRoom()
            self.agent_dispatch = FakeDispatch()

        async def aclose(self):
            seen["closed"] += 1

    monkeypatch.setattr(voice.api, "LiveKitAPI", FakeLiveKitAPI)
    asyncio.run(
        voice._create_explicit_voice_dispatch(
            room_name="aqlyra-voice-private-room",
            metadata='{"mode":"normal"}',
        )
    )
    assert seen["dispatches"] == 1
    assert seen["room_creations"] == 1
    assert seen["order"] == ["room_create", "agent_dispatch"]
    assert seen["room_name"] == "aqlyra-voice-private-room"
    assert seen["empty_timeout"] == 180
    assert seen["closed"] == 1
    assert seen["agent_name"] == "aqlyra-voice"
    assert seen["room"] == "aqlyra-voice-private-room"
    assert json.loads(seen["metadata"]) == {"mode": "normal"}
    assert seen["url"] == "wss://voice.test.invalid"
    assert seen["key"] == "voice-test-key"
    assert seen["secret"] == "voice-test-secret-do-not-use"


def test_explicit_dispatch_fails_closed_without_secret_in_logs(monkeypatch, caplog):
    # Preserve the real guard before the offline fixture stubs dispatch.
    original_guard = voice._dispatch_voice_agent
    _configure(monkeypatch)
    private_error = "provider-error-including-private-secret"
    async def fail_dispatch(*, room_name, metadata):
        raise RuntimeError(private_error)

    monkeypatch.setattr(voice, "_create_explicit_voice_dispatch", fail_dispatch)
    # Bypass the standard contract mock, exercising real dispatch guard.
    with pytest.raises(
        voice.VoiceDispatchUnavailableError,
        match="Voice agent could not be started",
    ):
        original_guard(
            room_name="aqlyra-voice-room",
            metadata='{"secret":"should-never-be-logged"}',
        )
    assert private_error not in caplog.text
    assert "should-never-be-logged" not in caplog.text
    assert "error_type=RuntimeError" in caplog.text


def test_room_create_provider_error_is_safe_and_does_not_dispatch(monkeypatch, caplog):
    import asyncio

    _configure(monkeypatch)
    seen = {"dispatches": 0, "closed": 0}

    class FakeRoom:
        async def create_room(self, request):
            raise voice.api.ServerError(
                "not_found", "provider-secret-and-room-private",
                status=404, metadata={"secret": "never-log-this"},
            )

    class FakeDispatch:
        async def create_dispatch(self, request):
            seen["dispatches"] += 1

    class FakeLiveKitAPI:
        def __init__(self, **kwargs):
            self.room = FakeRoom()
            self.agent_dispatch = FakeDispatch()

        async def aclose(self):
            seen["closed"] += 1

    monkeypatch.setattr(voice.api, "LiveKitAPI", FakeLiveKitAPI)
    with pytest.raises(voice.api.ServerError):
        asyncio.run(
            voice._create_explicit_voice_dispatch(
                room_name="aqlyra-voice-private-room",
                metadata='{"document_ids":["private"]}',
            )
        )
    assert seen == {"dispatches": 0, "closed": 1}
    assert "phase=room_create status=404 code=not_found" in caplog.text
    assert "provider-secret-and-room-private" not in caplog.text
    assert "never-log-this" not in caplog.text
    assert "document_ids" not in caplog.text


def test_livekit_auth_probe_uses_read_only_list_rooms(monkeypatch):
    _configure(monkeypatch)
    observed = {"listed": 0, "closed": 0}

    class FakeRoom:
        async def list_rooms(self, request):
            observed["listed"] += 1
            observed["request_type"] = type(request).__name__

    class FakeLiveKitAPI:
        def __init__(self, **kwargs):
            self.room = FakeRoom()

        async def aclose(self):
            observed["closed"] += 1

    monkeypatch.setattr(voice.api, "LiveKitAPI", FakeLiveKitAPI)
    assert voice.probe_livekit_credentials_once() is True
    assert observed == {
        "listed": 1,
        "request_type": "ListRoomsRequest",
        "closed": 1,
    }


def test_livekit_auth_probe_401_never_logs_private_exception(monkeypatch, caplog):
    _configure(monkeypatch)
    secret_message = "private-token-do-not-print"

    class AuthFailure(Exception):
        status = 401

    async def deny():
        raise AuthFailure(secret_message)

    monkeypatch.setattr(voice, "_read_only_livekit_auth_probe", deny)
    assert voice.probe_livekit_credentials_once() is False
    assert "voice_provider_auth_probe result=FAIL status=401" in caplog.text
    assert "error_type=AuthFailure" in caplog.text
    assert secret_message not in caplog.text
