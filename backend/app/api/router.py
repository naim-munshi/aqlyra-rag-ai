from fastapi import APIRouter

from app.api.web_research import router as web_research_router
from app.api.agent_harness import router as agent_harness_router
from app.api.browser_agent import router as browser_agent_router
from app.api.study_abroad import router as study_abroad_router
from app.api.study_fit import router as study_fit_router
from app.api.study_evidence_brief import router as study_evidence_brief_router
from app.api.study_program_research import router as study_program_research_router
from app.api.artifacts import router as artifacts_router
from app.api.admin import router as admin_router
from app.api.admin_users import router as admin_users_router
from app.api.cloud_uploads import router as cloud_uploads_router
from app.api.guest import router as guest_router

from app.api.auth import (
    router as auth_router,
)
from app.api.conversations import (
    router as conversations_router,
)
from app.api.documents import (
    router as documents_router,
)
from app.api.embedding_indexing import (
    router as embedding_indexing_router,
)
from app.api.memories import (
    router as memories_router,
)
from app.api.projects import (
    router as projects_router,
)
from app.api.rag import (
    router as rag_router,
)
from app.api.retrieval import (
    router as retrieval_router,
)
from app.api.users import (
    router as users_router,
)
from app.api.voice import (
    router as voice_router,
)
from app.api.v1.health import (
    router as health_router,
)


api_router = APIRouter()

api_router.include_router(
    health_router
)

api_router.include_router(guest_router)

api_router.include_router(
    auth_router
)

api_router.include_router(
    users_router
)

api_router.include_router(
    conversations_router
)

api_router.include_router(
    memories_router
)

api_router.include_router(
    projects_router
)

api_router.include_router(
    documents_router
)

api_router.include_router(
    embedding_indexing_router
)

api_router.include_router(
    retrieval_router
)

api_router.include_router(
    rag_router
)

api_router.include_router(
    voice_router
)

api_router.include_router(web_research_router)

api_router.include_router(agent_harness_router)

api_router.include_router(browser_agent_router)
api_router.include_router(study_abroad_router)
api_router.include_router(study_fit_router)
api_router.include_router(study_evidence_brief_router)
api_router.include_router(study_program_research_router)
api_router.include_router(artifacts_router)
api_router.include_router(admin_router)
api_router.include_router(admin_users_router)
api_router.include_router(cloud_uploads_router)
