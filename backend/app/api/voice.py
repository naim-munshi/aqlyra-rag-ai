import logging

from fastapi import (
    APIRouter,
    Depends,
    Response,
    HTTPException,
    status,
)
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_current_user,
)
from app.core.rate_limit import (
    limit_voice_request,
)
from app.database.connection import get_db
from app.models.user import User
from app.schemas.voice import (
    VoiceSessionCreate,
    VoiceSessionResponse,
)
from app.services.voice_session_service import (
    VoiceConfigurationError,
    VoiceConversationModeError,
    VoiceConversationNotFoundError,
    VoiceDocumentValidationError,
    create_voice_session,
    voice_is_ready,
    missing_voice_configuration_keys,
)


logger = logging.getLogger(__name__)

PRIVATE_VOICE_HEADERS = {"Cache-Control": "private, no-store", "Pragma": "no-cache", "Expires": "0"}

router = APIRouter(
    prefix="/voice",
    tags=["Voice"],
)


@router.get("/status")
def voice_status(
    response: Response,
    _current_user: User = Depends(get_current_user),
) -> dict[str, object]:
    """Credential-free and private; readiness does not assert a live RTC call."""
    response.headers.update(PRIVATE_VOICE_HEADERS)
    available = voice_is_ready()
    if not available:
        # Operators need an actionable reason when a worker is Online
        # but the Render API is unable to mint real LiveKit sessions.
        # Never log values: provider URLs, keys and JWTs are sensitive.
        logger.warning(
            "voice_realtime_unavailable missing_configuration_keys=%s",
            ",".join(missing_voice_configuration_keys()) or "other",
        )
    return {
        "available": available,
        "detail": (
            "Voice calling is ready to connect."
            if available
            else "Voice calling is not available yet. "
                 "Please continue with text chat."
        ),
    }


@router.post(
    "/session",
    response_model=VoiceSessionResponse,
    dependencies=[
        Depends(limit_voice_request),
    ],
)
def create_voice_session_endpoint(
    request: VoiceSessionCreate,
    response: Response,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> VoiceSessionResponse:
    response.headers.update(PRIVATE_VOICE_HEADERS)
    try:
        result = create_voice_session(
            db=db,
            user=current_user,
            mode=request.mode,
            conversation_id=(
                request.conversation_id
            ),
            title=request.title,
            document_ids=tuple(
                request.document_ids
            ),
        )

    except VoiceConfigurationError as exc:
        raise HTTPException(
            status_code=(
                status
                .HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail=str(exc),
            headers=PRIVATE_VOICE_HEADERS,
        ) from exc

    except (
        VoiceConversationModeError,
        VoiceDocumentValidationError,
    ) as exc:
        raise HTTPException(
            status_code=(
                status
                .HTTP_422_UNPROCESSABLE_CONTENT
            ),
            detail=str(exc),
            headers=PRIVATE_VOICE_HEADERS,
        ) from exc

    except VoiceConversationNotFoundError as exc:
        raise HTTPException(
            status_code=(
                status.HTTP_404_NOT_FOUND
            ),
            detail=str(exc),
            headers=PRIVATE_VOICE_HEADERS,
        ) from exc

    return VoiceSessionResponse(
        server_url=result.server_url,
        participant_token=(
            result.participant_token
        ),
        room_name=result.room_name,
        conversation_id=(
            result.conversation_id
        ),
        mode=result.mode,
    )
