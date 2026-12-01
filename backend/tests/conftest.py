import os
import shutil
import tempfile
from collections.abc import Generator
from pathlib import Path

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    (
        "postgresql+psycopg://postgres:postgres"
        "@localhost:5432/aqlyra_rag_ai_test"
    ),
)

TEST_UPLOAD_DIR = Path(
    tempfile.mkdtemp(
        prefix="aqlyra-rag-test-uploads-"
    )
)

os.environ["SECRET_KEY"] = (
    "test-only-secret-key-do-not-use-in-production"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["UPLOAD_DIR"] = str(TEST_UPLOAD_DIR)
os.environ["DEBUG"] = "false"
os.environ["EMBEDDING_PROVIDER"] = "deterministic"
os.environ["LLM_PROVIDER"] = "deterministic"
os.environ["EMAIL_VERIFICATION_REQUIRED"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models import (
    CloudUploadIntent,
    Conversation,
    Document,
    DocumentChunk,
    DocumentUnit,
    EmbeddingRecord,
    EmailVerificationCode,
    Memory,
    MemoryEmbedding,
    Message,
    PasswordResetCode,
    RefreshSession,
    User,
    StudyCase,
    StudyCaseDocument,
    StudyResearchReport,
    StudyUniversity,
)

_REGISTERED_MODELS = (
    User,
    CloudUploadIntent,
    Conversation,
    Message,
    Document,
    DocumentUnit,
    DocumentChunk,
    EmbeddingRecord,
    EmailVerificationCode,
    Memory,
    MemoryEmbedding,
    RefreshSession,
)

test_engine = create_engine(
    TEST_DATABASE_URL,
    pool_pre_ping=True,
)

TestingSessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=test_engine,
)


def clear_test_uploads() -> None:
    shutil.rmtree(
        TEST_UPLOAD_DIR,
        ignore_errors=True,
    )

    TEST_UPLOAD_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )


@pytest.fixture(
    scope="session",
)
def prepare_test_database() -> Generator[
    None,
    None,
    None,
]:
    # Fresh PostgreSQL test databases do not enable
    # pgvector automatically, even when using the pgvector
    # Docker image. The schema contains VECTOR columns.
    with test_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE EXTENSION IF NOT EXISTS vector"
        )

    Base.metadata.drop_all(
        bind=test_engine
    )

    Base.metadata.create_all(
        bind=test_engine
    )

    clear_test_uploads()

    yield

    Base.metadata.drop_all(
        bind=test_engine
    )

    test_engine.dispose()

    shutil.rmtree(
        TEST_UPLOAD_DIR,
        ignore_errors=True,
    )


@pytest.fixture
def db_session(
    prepare_test_database: None,
) -> Generator[
    Session,
    None,
    None,
]:
    session = TestingSessionLocal()

    try:
        yield session

    finally:
        session.close()

        with test_engine.begin() as connection:
            for table in reversed(
                Base.metadata.sorted_tables
            ):
                connection.execute(
                    table.delete()
                )

        clear_test_uploads()


@pytest.fixture
def client(
    db_session: Session,
) -> Generator[
    TestClient,
    None,
    None,
]:
    def override_get_db() -> Generator[
        Session,
        None,
        None,
    ]:
        yield db_session

    app.dependency_overrides[
        get_db
    ] = override_get_db

    try:
        with TestClient(
            app
        ) as test_client:
            yield test_client

    finally:
        app.dependency_overrides.clear()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Classify collected tests by their direct database/API boundary.

    Tests using the shared PostgreSQL session or FastAPI TestClient are
    integration tests. Tests that exercise isolated functions/services with
    fakes and no database fixture are unit tests. A module that directly
    opens the configured test SessionLocal is also integration-scoped.
    """
    for item in items:
        fixture_names = set(item.fixturenames)
        module_globals = vars(item.module)
        uses_database_boundary = bool(
            {"client", "db_session"} & fixture_names
        ) or any(
            name in module_globals
            for name in ("SessionLocal", "TestingSessionLocal", "test_engine", "TestClient", "AsyncClient", "ASGITransport")
        )
        if uses_database_boundary:
            item.add_marker(pytest.mark.integration)
        else:
            item.add_marker(pytest.mark.unit)


@pytest.fixture(autouse=True)
def _prepare_database_for_integration_tests(
    request: pytest.FixtureRequest,
) -> None:
    """Prepare the disposable PostgreSQL schema for every DB/API test.

    Some integration tests create a module-level TestClient and therefore do
    not request the shared client fixture. Marker-based opt-in keeps
    database setup out of isolated unit tests while covering those direct
    API integration tests as well.
    """
    if request.node.get_closest_marker("integration") is not None:
        request.getfixturevalue("prepare_test_database")
