"""Persistent, tenant-safe document indexing using existing Document.status.

No new database table, broker or fragile in-memory job list. A queued
document survives process shutdown. PostgreSQL SKIP LOCKED provides the
atomic claim; the content always comes from the verified private object.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.core.datetime_utils import utc_now_naive
from app.database.connection import SessionLocal, bind_authenticated_tenant, require_bound_tenant
from app.database import connection as connection_module
from app.models.document import Document
from app.models.cloud_upload_intent import CloudUploadIntent
from app.services.cloud_process_io import cloud_processing_source
from app.services.document_processing_service import (
    mark_processing_claim_failed, process_document,
)
from app.parsers.types import DocumentParsingError


_IMAGE_INDEX_FAILURE_REASONS = {
    "Image OCR exceeds supported pixel limit": "image_ocr_pixel_limit",
    "Tesseract OCR is not installed or cannot be found": "image_ocr_unavailable",
    "Tesseract could not process the image": "image_ocr_failed",
    "Image OCR timed out": "image_ocr_timeout",
    "The image could not be opened": "image_invalid",
    "OCR could not extract readable text from the image": "image_ocr_no_readable_text",
}


# Whitelist only constant parser error categories; never write user bytes,
# exception trace, page text, file names, or provider token into logs.
def safe_index_failure_reason(exc: Exception) -> str:
    if not isinstance(exc, DocumentParsingError):
        return type(exc).__name__
    message = str(exc)
    if message in _IMAGE_INDEX_FAILURE_REASONS:
        return _IMAGE_INDEX_FAILURE_REASONS[message]
    if "no searchable text" in message:
        return "pdf_no_searchable_text"
    if "OCR page limit" in message:
        return "pdf_ocr_page_limit"
    if "OCR page timed out" in message:
        return "pdf_ocr_timeout"
    if "OCR components unavailable" in message:
        return "pdf_ocr_unavailable"
    if "PDF page structure" in message or "PDF file could not be read" in message:
        return "pdf_invalid_structure"
    if "PDF page raster" in message or "PDF image dimensions" in message:
        return "pdf_raster_limit"
    return "document_parse_error_other"

log = logging.getLogger(__name__)
# Keep the background queue aligned with the actual parser registry.
# Images are processed with bounded OCR, not synthetic embeddings.
INDEXABLE_EXTENSIONS = frozenset({
    ".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv",
    ".png", ".jpg", ".jpeg", ".webp",
})
_RECLAIM_AFTER = timedelta(minutes=30)


def should_index(extension: str) -> bool:
    return extension.lower() in INDEXABLE_EXTENSIONS


def enqueue_document(
    *, db: Session, owner_id: str, document_id: str,
) -> Document | None:
    """Owner-scoped retry/queue; never discard the previous file or chunks."""
    if not settings.KNOWLEDGE_AUTO_INDEX_ENABLED:
        return None
    document = db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.user_id == owner_id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if document is None:
        return None
    if not should_index(document.file_extension):
        return document
    if document.status in ("uploaded", "failed"):
        document.status = "queued"
        document.error_message = None
        db.commit()
        db.refresh(document)
    return document


def requeue_verified_legacy_cloud_documents(
    db: Session, *, limit: int = 10,
) -> int:
    """One-shot operator recovery of old durable uploads, never local files.

    Only completed owner-matched upload intents qualify. The subsequent
    worker verifies immutable cloud bytes and checksum before parsing.
    No file deletion, ownership changes, or reprocessing of ready files.
    """
    if not settings.KNOWLEDGE_AUTO_INDEX_ENABLED:
        return 0
    if not settings.PRIVATE_OBJECT_STORAGE_ENABLED:
        return 0
    if not 1 <= limit <= 25:
        raise ValueError("Backfill batch limit must be 1..25")
    try:
        documents = list(db.scalars(
            select(Document)
            .where(
                select(CloudUploadIntent.id).where(
                    CloudUploadIntent.document_id == Document.id,
                    CloudUploadIntent.user_id == Document.user_id,
                    CloudUploadIntent.status == "completed",
                    CloudUploadIntent.deleted_at.is_(None),
                    ("cloud://" + CloudUploadIntent.final_object_key) == Document.storage_path,
                    CloudUploadIntent.expected_size == Document.file_size,
                    CloudUploadIntent.expected_sha256 == Document.checksum_sha256,
                ).exists(),
                Document.status == "uploaded",
                Document.storage_path.like("cloud://%"),
                Document.file_extension.in_(tuple(INDEXABLE_EXTENSIONS)),
            )
            .order_by(Document.created_at, Document.id)
            .limit(limit)
            .with_for_update(of=Document, skip_locked=True)
        ).all())
        for document in documents:
            document.status = "queued"
            document.error_message = None
        db.commit()
        log.info(
            "knowledge_legacy_cloud_backfill queued=%s", len(documents)
        )
        return len(documents)
    except Exception:
        db.rollback()
        raise


def _claim_next_document(db: Session) -> tuple[str, datetime] | None:
    """Atomically claim one queued row across any number of app workers."""
    statement = (
        select(Document)
        .where(
            Document.status == "queued",
            Document.file_extension.in_(tuple(INDEXABLE_EXTENSIONS)),
        )
        .order_by(Document.created_at, Document.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    try:
        document = db.scalar(statement)
        if document is None:
            db.rollback()
            return None
        document_id = document.id
        claim_time = utc_now_naive()
        document.status = "processing"
        document.error_message = None
        document.updated_at = claim_time
        db.commit()
        return document_id, claim_time
    except Exception:
        db.rollback()
        raise


def claim_next_document(db: Session) -> str | None:
    claim = _claim_next_document(db)
    return claim[0] if claim is not None else None


def reclaim_stale_processing(db: Session) -> int:
    """Recover abandoned rows without waiting on or overlapping live jobs."""
    threshold = utc_now_naive() - _RECLAIM_AFTER
    try:
        documents = db.scalars(
            select(Document)
            .where(
                Document.status == "processing",
                Document.updated_at < threshold,
                Document.file_extension.in_(tuple(INDEXABLE_EXTENSIONS)),
            )
            .order_by(Document.updated_at, Document.id)
            .limit(25)
            .with_for_update(skip_locked=True)
        ).all()
        for document in documents:
            document.status = "queued"
        db.commit()
        return len(documents)
    except Exception:
        db.rollback()
        raise


def _claim_signed_document() -> tuple[str, str, datetime] | None:
    """The queue credential can claim metadata only, never open private data."""
    with connection_module._worker_queue_session_factory()() as db:
        db.info[connection_module._WORKER_QUEUE_INFO_KEY] = True
        claim = db.execute(text("SELECT * FROM aqlyra_worker_queue.claim_next()")).one_or_none()
        db.commit()
        if claim is None:
            return None
        return claim.document_id, claim.owner_id, claim.claimed_at


def _reclaim_signed_documents() -> int:
    with connection_module._worker_queue_session_factory()() as db:
        db.info[connection_module._WORKER_QUEUE_INFO_KEY] = True
        count = db.execute(text("SELECT aqlyra_worker_queue.reclaim_stale()")).scalar_one()
        db.commit()
        return int(count)


def _load_signed_claim(db: Session, document_id: str, owner_id: str, claim_time: datetime):
    require_bound_tenant(db, owner_id)
    return db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.user_id == owner_id,
            Document.status == "processing",
            Document.updated_at == claim_time,
            Document.storage_path.like("cloud://%"),
        ).with_for_update().execution_options(populate_existing=True)
    )


def _run_signed_index_job() -> bool:
    claim = _claim_signed_document()
    if claim is None:
        return False
    document_id, owner_id, claim_time = claim
    # Use the existing signed tenant boundary for processing; do not grant
    # the queue login tenant membership, signing-key access or raw file reads.
    # This is staged in-process separation, not independent worker signing.
    with SessionLocal() as db:
        bind_authenticated_tenant(db, owner_id)
        doc = _load_signed_claim(db, document_id, owner_id, claim_time)
        if doc is None:
            return True
        try:
            # Local-path indexing is deliberately unavailable in signed mode
            # until owner-bound filesystem storage is separately proven.
            with cloud_processing_source(db=db, owner_id=owner_id, document=doc) as source:
                process_document(db=db, document=doc, verified_source_path=source,
                                 claimed_for_worker=True)
            log.info("knowledge_index_complete doc_id=%s", document_id)
        except Exception as exc:
            mark_processing_claim_failed(db, document_id, claim_time, exc)
            log.warning("knowledge_index_failed doc_id=%s error_type=%s reason=%s",
                        document_id, type(exc).__name__, safe_index_failure_reason(exc))
    return True


def run_one_index_job() -> bool:
    """Process one durable claim while preventing concurrent reclamation."""
    if settings.TENANT_RLS_SIGNED_ASSERTIONS:
        return _run_signed_index_job()
    with SessionLocal() as db:
        claim = _claim_next_document(db)
        if claim is None:
            return False
        document_id, claim_time = claim
        doc = db.scalar(
            select(Document).where(
                Document.id == document_id,
                Document.status == "processing",
                Document.updated_at == claim_time,
            ).with_for_update().execution_options(populate_existing=True)
        )
        if doc is None:
            return True
        try:
            if doc.storage_path.startswith("cloud://"):
                with cloud_processing_source(
                    db=db, owner_id=doc.user_id, document=doc,
                ) as source:
                    process_document(
                        db=db, document=doc,
                        verified_source_path=source, claimed_for_worker=True,
                    )
            else:
                process_document(db=db, document=doc, claimed_for_worker=True)
            log.info("knowledge_index_complete doc_id=%s", document_id)
        except Exception as exc:
            # Cloud verification can fail before process_document is called.
            # Fence failure recording so it cannot overwrite a newer claim.
            mark_processing_claim_failed(db, document_id, claim_time, exc)
            log.warning(
                "knowledge_index_failed doc_id=%s error_type=%s reason=%s",
                document_id, type(exc).__name__, safe_index_failure_reason(exc),
            )
    return True


class KnowledgeIndexWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not settings.KNOWLEDGE_AUTO_INDEX_ENABLED:
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="aqlyra-knowledge-index",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        # Reclaim stale work every 30 minutes, not every poll.
        last_reclaim = None
        while not self._stop.is_set():
            try:
                now = utc_now_naive()
                if last_reclaim is None or now - last_reclaim > timedelta(minutes=30):
                    if settings.TENANT_RLS_SIGNED_ASSERTIONS:
                        _reclaim_signed_documents()
                    else:
                        with SessionLocal() as db:
                            reclaim_stale_processing(db)
                    last_reclaim = now
                if run_one_index_job():
                    continue
            except Exception as exc:
                log.warning("knowledge_worker_unavailable error_type=%s",
                            type(exc).__name__)
            self._stop.wait(settings.KNOWLEDGE_INDEX_POLL_SECONDS)
