import json
import time

from fastapi.responses import StreamingResponse
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    status,
)
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.logging import app_logger
from app.core.rate_limit import (
    limit_chat_request,
)
from app.database.connection import get_db
from app.embeddings import EmbeddingError, EmbeddingProviderQuotaError
from app.llms import (
    LLMProviderRequestError,
    LLMProviderRateLimitError,
    LLMProviderPayloadTooLargeError,
    LLMProviderResponseError,
    LLMValidationError,
)
from app.models.user import User
from app.rag import (
    CitationValidationError,
    GroundedAnswerError,
)
from app.retrieval import (
    RetrievalProviderError,
    RetrievalValidationError,
)
from app.schemas.conversation import (
    ChatTurnResponse,
    ConversationCreate,
    ConversationMessageCreate,
    ConversationResponse,
    ConversationUpdate,
    MessageResponse,
)
from app.services.smart_web_router import route_web_request, can_recover_public_profile
from app.services.reasoning_policy import select_public_reasoning_mode
from app.services.agent_harness_service import (
    AgentInputRejected, AgentBudgetExceeded, AgentBudgetUnavailable, AgentRunDeadlineExceeded,
)
from app.services.web_research_service import (
    WebResearchUnavailable,
    WebResearchEvidenceError,
)
from app.services.chat_service import (
    ChatValidationError,
    execute_chat_turn,
    resolve_public_research_followup,
    stream_normal_chat_reply,
)
from app.services.memory_extraction_service import (
    extract_memories_best_effort,
)
from app.services.conversation_document_service import (
    ConversationDocumentScopeError,
    resolve_conversation_document_scope,
)
from app.services.conversation_service import (
    create_conversation,
    delete_conversation,
    get_conversation_for_user,
    list_conversations_for_user,
    list_messages_for_conversation,
    persist_chat_turn,
    update_conversation,
)
from app.services.project_service import get_project_for_user


router = APIRouter(
    prefix="/conversations",
    tags=["Conversations"],
)


def _conversation_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Conversation not found",
    )


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation_endpoint(
    request: ConversationCreate,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    if request.project_id is not None:
        project = get_project_for_user(
            db=db,
            user_id=str(current_user.id),
            project_id=request.project_id,
        )

        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
            )

        if project.mode != request.mode:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Project mode must match "
                    "conversation mode"
                ),
            )

    return create_conversation(
        db=db,
        user_id=str(current_user.id),
        title=request.title,
        mode=request.mode,
        project_id=request.project_id,
    )


@router.get(
    "",
    response_model=list[ConversationResponse],
)
def list_conversations_endpoint(
    limit: int = Query(
        default=50,
        ge=1,
        le=100,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> list[ConversationResponse]:
    return list_conversations_for_user(
        db=db,
        user_id=str(current_user.id),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
def list_messages_endpoint(
    conversation_id: str,
    limit: int = Query(
        default=100,
        ge=1,
        le=200,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> list[MessageResponse]:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    return list_messages_for_conversation(
        db=db,
        conversation_id=conversation.id,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{conversation_id}/messages",
    response_model=ChatTurnResponse,
    dependencies=[
        Depends(limit_chat_request),
    ],
)
def create_message_endpoint(
    conversation_id: str,
    request: ConversationMessageCreate,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> ChatTurnResponse:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    try:
        document_scope = (
            resolve_conversation_document_scope(
                db=db,
                conversation=conversation,
                requested_document_ids=tuple(
                    request.document_ids
                ),
            )
        )

        result = execute_chat_turn(
            db=db,
            conversation=conversation,
            message=request.content,
            document_ids=(
                document_scope
                .effective_document_ids
            ),
            top_k=request.top_k,
            web_mode=request.web_mode,
        )

    except AgentInputRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AgentBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except AgentBudgetUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AgentRunDeadlineExceeded as exc:
        raise HTTPException(status_code=504, detail="Knowledge research ran out of time.") from exc
    except WebResearchUnavailable as exc:
        raise HTTPException(status_code=503, detail="Web research provider unavailable or unconfigured") from exc
    except WebResearchEvidenceError as exc:
        raise HTTPException(status_code=422, detail="Web research could not verify the cited sources") from exc

    except (
        RetrievalValidationError,
        ChatValidationError,
        ConversationDocumentScopeError,
    ) as exc:
        raise HTTPException(
            status_code=(
                status
                .HTTP_422_UNPROCESSABLE_CONTENT
            ),
            detail=str(exc),
        ) from exc

    except (
        RetrievalProviderError,
        LLMValidationError,
    ) as exc:
        app_logger.exception(
            "Conversation provider "
            "configuration failed: "
            f"conversation_id={conversation.id}"
        )

        raise HTTPException(
            status_code=(
                status
                .HTTP_500_INTERNAL_SERVER_ERROR
            ),
            detail=(
                "Conversation provider "
                "configuration failed"
            ),
        ) from exc

    except EmbeddingProviderQuotaError as exc:
        app_logger.warning(
            "knowledge_embedding_quota_exhausted conversation_id=%s",
            conversation.id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Document search is temporarily unavailable because "
                "the embedding service quota was exhausted. "
                "Use Normal chat for general questions or try again later."
            ),
        ) from exc

    except LLMProviderPayloadTooLargeError as exc:
        app_logger.warning("conversation_llm_payload_too_large")
        raise HTTPException(
            status_code=413,
            detail="AI request is too long for the current provider. Shorten the message or use document upload.",
        ) from exc

    except LLMProviderRateLimitError as exc:
        app_logger.warning("conversation_llm_rate_limited")
        raise HTTPException(
            status_code=429,
            detail="AI provider rate limit reached. Try again shortly.",
        ) from exc

    except (
        EmbeddingError,
        LLMProviderRequestError,
    ) as exc:
        app_logger.exception(
            "Conversation provider request failed: "
            f"conversation_id={conversation.id}"
        )

        raise HTTPException(
            status_code=(
                status
                .HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail=(
                "Conversation provider service "
                "is unavailable"
            ),
        ) from exc

    except (
        LLMProviderResponseError,
        CitationValidationError,
        GroundedAnswerError,
    ) as exc:
        app_logger.exception(
            "Conversation answer validation failed: "
            f"conversation_id={conversation.id}"
        )

        raise HTTPException(
            status_code=(
                status.HTTP_502_BAD_GATEWAY
            ),
            detail=(
                "The generated conversation answer "
                "failed validation"
            ),
        ) from exc

    user_message, assistant_message = (
        persist_chat_turn(
            db=db,
            conversation=conversation,
            user_content=(
                request.display_content
                if request.display_content
                is not None
                else request.content
            ),
            assistant_content=result.content,
            mode=result.mode,
            provider_name=(
                result.provider_name
            ),
            model_name=result.model_name,
            response_id=result.response_id,
            citations=list(
                result.citations
            ),
            is_refusal=result.is_refusal,
            input_tokens=result.input_tokens,
            output_tokens=(
                result.output_tokens
            ),
            total_tokens=(
                result.total_tokens
            ),
            evidence_tokens=(
                result.evidence_tokens
            ),
            title_source_content=(
                request.content
            ),
            scope_document_ids=(
                document_scope
                .new_document_ids
            ),
            attachment_document_ids=tuple(
                request.document_ids
            ),
        )
    )

    extract_memories_best_effort(
        db=db,
        user_id=str(current_user.id),
        source_message_id=user_message.id,
    )

    return ChatTurnResponse(
        conversation_id=conversation.id,
        mode=conversation.mode,
        user_message=user_message,
        assistant_message=assistant_message,
    )



def _encode_stream_event(
    event_name: str,
    payload: dict,
) -> str:
    data = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    return (
        f"event: {event_name}\n"
        f"data: {data}\n\n"
    )


@router.post(
    "/{conversation_id}/messages/stream",
    dependencies=[
        Depends(limit_chat_request),
    ],
)
def create_message_stream_endpoint(
    conversation_id: str,
    request: ConversationMessageCreate,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    if conversation.mode != "normal":
        raise HTTPException(
            status_code=(
                status.HTTP_409_CONFLICT
            ),
            detail=(
                "Streaming currently supports "
                "normal conversations only"
            ),
        )

    user_id = str(current_user.id)
    user_content = request.content
    user_display_content = (
        request.display_content
        if request.display_content
        is not None
        else request.content
    )

    def event_stream():
        stream_started = time.perf_counter()
        first_delta_logged = False
        yield _encode_stream_event(
            "start",
            {
                "conversation_id": (
                    conversation.id
                ),
                "mode": "normal",
            },
        )

        try:
            generation = None

            # Streaming must enforce the exact same owner/status contract
            # as the JSON endpoint before any LLM or cloud object access.
            # In particular an uploaded, unindexed PHOTO may be inspected
            # in Converse; an unindexed PDF or another owner's photo may not.
            document_scope = resolve_conversation_document_scope(
                db=db,
                conversation=conversation,
                requested_document_ids=tuple(request.document_ids),
            )

            # Reconstruct only a public country follow-up after our exact
            # country clarification; never include private chat history
            # or personal memories in outgoing web research.
            public_question = (
                resolve_public_research_followup(
                    db=db, conversation=conversation, message=user_content,
                )
                if not request.document_ids and request.web_mode != "off"
                else user_content
            )
            selected_web = (
                select_public_reasoning_mode(
                    public_question, request.web_mode,
                    route_web_request(public_question, request.web_mode),
                    user_id=user_id,
                )
                if not request.document_ids
                else None
            )
            if selected_web is not None:
                yield _encode_stream_event(
                    "tool_status",
                    {"tool": "web", "status": "searching", "mode": selected_web},
                )
            # Buffer only eligible profile queries so a knowledge-gap draft
            # cannot be streamed/persisted before the bounded recovery attempt.
            # Ordinary conversation keeps the existing true streaming path.
            if (request.document_ids or selected_web is not None
                    or can_recover_public_profile(public_question, request.web_mode)):
                result = execute_chat_turn(
                    db=db,
                    conversation=conversation,
                    message=public_question,
                    document_ids=document_scope.effective_document_ids,
                    top_k=request.top_k,
                    web_mode=request.web_mode,
                    routed_web_mode=selected_web or "",
                )

                if result.content:
                    # This path emits only after the document/web answer has
                    # been fully assembled and validated. Never mislabel it
                    # as true LLM token-streaming TTFT.
                    app_logger.info(
                        "chat_stream_first_delta",
                        path_type="validated_full_answer",
                        elapsed_ms=round(
                            (time.perf_counter() - stream_started) * 1000, 2
                        ),
                    )
                    first_delta_logged = True
                    yield _encode_stream_event(
                        "delta",
                        {
                            "text": result.content,
                        },
                    )

                (
                    user_message,
                    assistant_message,
                ) = persist_chat_turn(
                    db=db,
                    conversation=conversation,
                    user_content=(
                        user_display_content
                    ),
                    assistant_content=(
                        result.content
                    ),
                    mode=result.mode,
                    provider_name=(
                        result.provider_name
                    ),
                    model_name=(
                        result.model_name
                    ),
                    response_id=(
                        result.response_id
                    ),
                    citations=list(
                        result.citations
                    ),
                    is_refusal=(
                        result.is_refusal
                    ),
                    input_tokens=(
                        result.input_tokens
                    ),
                    output_tokens=(
                        result.output_tokens
                    ),
                    total_tokens=(
                        result.total_tokens
                    ),
                    evidence_tokens=(
                        result.evidence_tokens
                    ),
                    title_source_content=(
                        request.content
                    ),
                    attachment_document_ids=tuple(
                        request.document_ids
                    ),
                )

                if user_display_content:
                    extract_memories_best_effort(
                        db=db,
                        user_id=user_id,
                        source_message_id=(
                            user_message.id
                        ),
                    )

                completed = ChatTurnResponse(
                    conversation_id=(
                        conversation.id
                    ),
                    mode="normal",
                    user_message=user_message,
                    assistant_message=(
                        assistant_message
                    ),
                )

                yield _encode_stream_event(
                    "complete",
                    completed.model_dump(
                        mode="json"
                    ),
                )

                return

            for event in stream_normal_chat_reply(
                db=db,
                conversation=conversation,
                message=public_question,
            ):
                if (
                    event.event_type
                    == "delta"
                ):
                    if event.delta_text:
                        if not first_delta_logged:
                            app_logger.info(
                                "chat_stream_first_delta",
                                path_type="normal_model_delta",
                                elapsed_ms=round(
                                    (time.perf_counter() - stream_started) * 1000, 2
                                ),
                            )
                            first_delta_logged = True
                        yield _encode_stream_event(
                            "delta",
                            {
                                "text": (
                                    event.delta_text
                                ),
                            },
                        )

                    continue

                if (
                    event.event_type
                    == "complete"
                ):
                    generation = (
                        event.generation
                    )

            if generation is None:
                raise (
                    LLMProviderResponseError(
                        "Conversation stream "
                        "ended without completion"
                    )
                )

            (
                user_message,
                assistant_message,
            ) = persist_chat_turn(
                db=db,
                conversation=conversation,
                user_content=(
                    user_display_content
                ),
                assistant_content=(
                    generation.text
                ),
                mode="normal",
                provider_name=(
                    generation.provider_name
                ),
                model_name=(
                    generation.model_name
                ),
                response_id=(
                    generation.response_id
                ),
                citations=[],
                is_refusal=False,
                input_tokens=(
                    generation.input_tokens
                ),
                output_tokens=(
                    generation.output_tokens
                ),
                total_tokens=(
                    generation.total_tokens
                ),
                evidence_tokens=None,
                title_source_content=(
                    request.content
                ),
            )

            extract_memories_best_effort(
                db=db,
                user_id=user_id,
                source_message_id=(
                    user_message.id
                ),
            )

            completed = ChatTurnResponse(
                conversation_id=(
                    conversation.id
                ),
                mode="normal",
                user_message=user_message,
                assistant_message=(
                    assistant_message
                ),
            )

            yield _encode_stream_event(
                "complete",
                completed.model_dump(
                    mode="json"
                ),
            )

        except (WebResearchUnavailable, WebResearchEvidenceError) as exc:
            yield _encode_stream_event(
                "error",
                {
                    "status": 503 if isinstance(exc, WebResearchUnavailable) else 422,
                    "code": "web_research_unavailable" if isinstance(exc, WebResearchUnavailable) else "web_research_evidence_error",
                    "detail": "Web research could not be completed with verified sources. Try again or select Web off.",
                },
            )

        except (ChatValidationError, ConversationDocumentScopeError) as exc:
            app_logger.info(
                "Conversation attachment "
                "validation failed: "
                f"conversation_id="
                f"{conversation.id}"
            )

            yield _encode_stream_event(
                "error",
                {
                    "status": 422,
                    "code": (
                        "conversation_validation_error"
                    ),
                    "detail": str(exc),
                },
            )

        except LLMValidationError:
            app_logger.exception(
                "Conversation stream provider "
                "configuration failed: "
                f"conversation_id="
                f"{conversation.id}"
            )

            yield _encode_stream_event(
                "error",
                {
                    "status": 500,
                    "code": (
                        "provider_configuration_failed"
                    ),
                    "detail": (
                        "Conversation provider "
                        "configuration failed"
                    ),
                },
            )

        except EmbeddingProviderQuotaError:
            app_logger.warning(
                "conversation_stream_embedding_quota_exhausted conversation_id=%s",
                conversation.id,
            )
            yield _encode_stream_event(
                "error",
                {
                    "status": 503,
                    "code": "embedding_quota_exhausted",
                    "detail": (
                        "Document search is temporarily unavailable because "
                        "the embedding service quota was exhausted. "
                        "Use Normal chat or try again later."
                    ),
                },
            )

        except LLMProviderPayloadTooLargeError:
            app_logger.warning("conversation_stream_llm_payload_too_large")
            yield _encode_stream_event(
                "error",
                {
                    "status": 413,
                    "code": "provider_payload_too_large",
                    "detail": "AI request is too long for the current provider. Shorten the message or use document upload.",
                },
            )

        except LLMProviderRateLimitError:
            app_logger.warning("conversation_stream_llm_rate_limited")
            yield _encode_stream_event(
                "error",
                {
                    "status": 429,
                    "code": "provider_rate_limited",
                    "detail": "AI provider rate limit reached. Try again shortly.",
                },
            )

        except LLMProviderRequestError:
            app_logger.exception(
                "Conversation stream provider "
                "request failed: "
                f"conversation_id="
                f"{conversation.id}"
            )

            yield _encode_stream_event(
                "error",
                {
                    "status": 503,
                    "code": (
                        "provider_unavailable"
                    ),
                    "detail": (
                        "Conversation provider "
                        "service is unavailable"
                    ),
                },
            )

        except LLMProviderResponseError:
            app_logger.exception(
                "Conversation stream response "
                "validation failed: "
                f"conversation_id="
                f"{conversation.id}"
            )

            yield _encode_stream_event(
                "error",
                {
                    "status": 502,
                    "code": (
                        "provider_response_invalid"
                    ),
                    "detail": (
                        "The generated conversation "
                        "answer failed validation"
                    ),
                },
            )

        except Exception:
            app_logger.exception(
                "Conversation stream failed: "
                f"conversation_id="
                f"{conversation.id}"
            )

            yield _encode_stream_event(
                "error",
                {
                    "status": 500,
                    "code": "internal_error",
                    "detail": (
                        "Conversation streaming "
                        "failed"
                    ),
                },
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
)
def get_conversation_endpoint(
    conversation_id: str,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    return conversation


@router.patch(
    "/{conversation_id}",
    response_model=ConversationResponse,
)
def update_conversation_endpoint(
    conversation_id: str,
    request: ConversationUpdate,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    target_mode = request.mode or conversation.mode

    project_id_set = (
        "project_id"
        in request.model_fields_set
    )

    target_project_id = (
        request.project_id
        if project_id_set
        else conversation.project_id
    )

    if (
        request.mode is not None
        and request.mode != conversation.mode
        and not project_id_set
    ):
        project_id_set = True
        target_project_id = None

    if (
        project_id_set
        and target_project_id is not None
    ):
        project = get_project_for_user(
            db=db,
            user_id=str(current_user.id),
            project_id=target_project_id,
        )

        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
            )

        if project.mode != target_mode:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Project mode must match "
                    "conversation mode"
                ),
            )

    return update_conversation(
        db=db,
        conversation=conversation,
        title=request.title,
        mode=request.mode,
        is_pinned=request.is_pinned,
        project_id=target_project_id,
        project_id_set=project_id_set,
    )


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_conversation_endpoint(
    conversation_id: str,
    current_user: User = Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
) -> Response:
    conversation = get_conversation_for_user(
        db=db,
        user_id=str(current_user.id),
        conversation_id=conversation_id,
    )

    if conversation is None:
        raise _conversation_not_found()

    delete_conversation(
        db=db,
        conversation=conversation,
    )

    return Response(
        status_code=status.HTTP_204_NO_CONTENT
    )
