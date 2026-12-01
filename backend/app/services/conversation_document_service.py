from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.conversation_document import (
    ConversationDocument,
)
from app.models.document import Document


MAX_CONVERSATION_DOCUMENTS = 50


class ConversationDocumentScopeError(
    ValueError
):
    pass


@dataclass(
    frozen=True,
    slots=True,
)
class ConversationDocumentScope:
    effective_document_ids: tuple[str, ...]
    new_document_ids: tuple[str, ...]


def list_conversation_document_ids(
    *,
    db: Session,
    conversation_id: str,
) -> tuple[str, ...]:
    statement = (
        select(
            ConversationDocument.document_id
        )
        .where(
            ConversationDocument.conversation_id
            == conversation_id
        )
        .order_by(
            ConversationDocument.created_at.asc(),
            ConversationDocument.document_id.asc(),
        )
    )

    return tuple(
        db.scalars(statement).all()
    )


def resolve_conversation_document_scope(
    *,
    db: Session,
    conversation: Conversation,
    requested_document_ids: tuple[str, ...],
) -> ConversationDocumentScope:
    if conversation.mode == "normal":
        # Normal-chat attachments are valid only for
        # the current turn. They are never persisted
        # into conversation_documents.
        effective_document_ids = (
            requested_document_ids
        )
        new_document_ids = ()

    elif conversation.mode == "knowledge":
        existing_document_ids = (
            list_conversation_document_ids(
                db=db,
                conversation_id=conversation.id,
            )
        )

        if len(set(requested_document_ids)) != len(requested_document_ids):
            raise ConversationDocumentScopeError(
                "Duplicate document selections are not allowed"
            )

        existing_set = set(existing_document_ids)
        existing_documents = {
            document.id: document
            for document in db.scalars(
                select(Document).where(
                    Document.id.in_(existing_document_ids)
                )
            ).all()
        } if existing_document_ids else {}

        # Preserve old Document rows and chunks. A newer ready upload with
        # the same owner+filename becomes the active Knowledge source.
        replaceable_names = {
            document.original_filename
            for document in existing_documents.values()
            if document.user_id == conversation.user_id
            and document.status == "ready"
        }
        latest_ready_by_name: dict[str, Document] = {}
        if replaceable_names:
            latest_ready_documents = db.scalars(
                select(Document)
                .where(
                    Document.user_id == conversation.user_id,
                    Document.status == "ready",
                    Document.original_filename.in_(replaceable_names),
                )
                .order_by(
                    Document.created_at.desc(),
                    Document.id.desc(),
                )
            ).all()
            for document in latest_ready_documents:
                latest_ready_by_name.setdefault(document.original_filename, document)

        effective_existing_ids: list[str] = []
        replacement_ids: list[str] = []
        for document_id in existing_document_ids:
            previous = existing_documents.get(document_id)
            replacement = (
                latest_ready_by_name.get(previous.original_filename)
                if previous is not None
                and previous.user_id == conversation.user_id
                and previous.status == "ready"
                else None
            )
            effective_id = document_id
            if (
                replacement is not None
                and replacement.id != document_id
                and replacement.created_at > previous.created_at
            ):
                effective_id = replacement.id
                replacement_ids.append(effective_id)
            if effective_id not in effective_existing_ids:
                effective_existing_ids.append(effective_id)

        requested_new_ids = [
            document_id
            for document_id in requested_document_ids
            if document_id not in existing_set
        ]
        new_document_ids = tuple(dict.fromkeys(
            requested_new_ids + replacement_ids
        ))
        effective_document_ids = tuple(
            effective_existing_ids
            + [
                document_id
                for document_id in requested_new_ids
                if document_id not in effective_existing_ids
            ]
        )

    else:
        raise ConversationDocumentScopeError(
            "Unsupported conversation mode"
        )

    if (
        len(effective_document_ids)
        > MAX_CONVERSATION_DOCUMENTS
    ):
        raise ConversationDocumentScopeError(
            "A knowledge conversation can "
            "reference at most 50 documents"
        )

    if not effective_document_ids:
        return ConversationDocumentScope(
            effective_document_ids=(),
            new_document_ids=(),
        )

    rows = db.execute(
        select(
            Document.id,
            Document.user_id,
            Document.status,
            Document.content_type,
        ).where(
            Document.id.in_(
                effective_document_ids
            )
        )
    ).all()

    documents = {
        row.id: row
        for row in rows
    }

    missing = [
        document_id
        for document_id
        in effective_document_ids
        if document_id not in documents
    ]

    if missing:
        raise ConversationDocumentScopeError(
            "One or more selected documents "
            "are not available"
        )

    wrong_owner = [
        document_id
        for document_id
        in effective_document_ids
        if (
            documents[document_id].user_id
            != conversation.user_id
        )
    ]

    if wrong_owner:
        raise ConversationDocumentScopeError(
            "One or more selected documents "
            "are not available"
        )

    # Knowledge/RAG requires completed indexing; uploaded files are
    # never eligible as ungrounded knowledge sources. Normal Converse
    # may inspect ONE uploaded image directly with the multimodal
    # provider, after the same per-owner and existence checks above.
    # The image itself is independently verified against the cloud
    # upload intent + stored SHA256 before pixels reach the provider.
    direct_image_turn = (
        conversation.mode == "normal"
        and len(effective_document_ids) == 1
    )
    direct_image_types = {
        "image/png",
        "image/jpeg",
        "image/webp",
    }
    not_ready = [
        document_id
        for document_id in effective_document_ids
        if not (
            documents[document_id].status == "ready"
            or (
                direct_image_turn
                and documents[document_id].status == "uploaded"
                and documents[document_id].content_type in direct_image_types
            )
        )
    ]

    if not_ready:
        raise ConversationDocumentScopeError(
            "Selected documents must be "
            "processed and ready"
        )

    return ConversationDocumentScope(
        effective_document_ids=(
            effective_document_ids
        ),
        new_document_ids=(
            new_document_ids
        ),
    )
