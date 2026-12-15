"""No external credentials or cloud I/O: security contract for offsite backup."""
import hashlib
import importlib.util
import io
from pathlib import Path
from uuid import uuid4

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "offsite_neon_export.py"
_spec = importlib.util.spec_from_file_location("aqlyra_offsite_export", _SCRIPT)
assert _spec and _spec.loader
backup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup)


def test_backup_prefix_is_unique_even_when_started_same_second():
    stamp = "20261111T130000Z"
    first = backup._unique_backup_prefix(stamp)
    second = backup._unique_backup_prefix(stamp)
    assert first != second
    assert first.startswith("aqlyra/backup-v1/" + stamp + "-")
    assert second.startswith("aqlyra/backup-v1/" + stamp + "-")
    with pytest.raises(backup.BackupRefused):
        backup._unique_backup_prefix("../unsafe")


def test_pg18_export_image_must_be_an_immutable_reviewed_digest(monkeypatch):
    monkeypatch.delenv("AQ_PG18_IMAGE", raising=False)
    with pytest.raises(backup.BackupRefused):
        backup._pinned_pg18_image()
    monkeypatch.setenv("AQ_PG18_IMAGE", "postgres:18")
    with pytest.raises(backup.BackupRefused):
        backup._pinned_pg18_image()
    pinned = "postgres:18@sha256:" + ("a" * 64)
    monkeypatch.setenv("AQ_PG18_IMAGE", pinned)
    assert backup._pinned_pg18_image() == pinned


def test_offsite_backup_fails_closed_without_confirmed_environment(monkeypatch):
    monkeypatch.delenv("AQ_OFFSITE_BACKUP_ENABLED", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(backup.BackupRefused):
        backup._preflight()


def test_backup_refuses_same_source_and_destination(monkeypatch):
    values = {
        "GITHUB_ACTIONS": "true",
        "AQ_OFFSITE_BACKUP_ENABLED": "yes",
        "AQ_OFFSITE_BACKUP_CONFIRMED": "offsite-v1",
        "AQ_AGE_PUBLIC_RECIPIENT": "age1" + "q" * 60,
        "AQ_OFFSITE_BUCKET": "same-backup-bucket",
        "AQ_SOURCE_BUCKET": "same-backup-bucket",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(backup.BackupRefused):
        backup._preflight()


def test_completed_owner_objects_have_safe_nonplaintext_archive_paths():
    owner = str(uuid4())
    key = f"final/documents/{owner}/{uuid4()}.pdf"
    sha = hashlib.sha256(b"safe synthetic").hexdigest()
    archive = backup._key_and_label(key=key, owner=owner, expected_sha=sha, size=14)
    assert archive.startswith("objects/")
    assert archive.endswith(".bin")
    assert owner not in archive
    assert key not in archive


@pytest.mark.parametrize("bad", [
    "final/documents/other-owner/example.pdf",
    "final/documents/../../private.pdf",
    "../secrets",
    "/absolute/file.pdf",
    "staging/key.pdf",
])
def test_untrusted_key_never_becomes_tar_path(bad):
    with pytest.raises(backup.BackupRefused):
        backup._key_and_label(
            key=bad, owner=str(uuid4()),
            expected_sha=hashlib.sha256(b"ok").hexdigest(), size=2,
        )


def test_object_reader_validates_streaming_sha_and_truncation():
    content = b"public-only" * 10
    reader = backup._VerifyingObjectReader(io.BytesIO(content), len(content))
    result = bytearray()
    while True:
        part = reader.read(13)
        if not part:
            break
        result.extend(part)
    assert bytes(result) == content
    reader.verify(hashlib.sha256(content).hexdigest())

    corrupt = backup._VerifyingObjectReader(io.BytesIO(b"wrong"), len(content))
    with pytest.raises(backup.BackupRefused):
        while_part = corrupt.read(len(content))
        corrupt.read(len(content))


def test_object_reader_rejects_checksum_drift():
    data = b"public-only"
    reader = backup._VerifyingObjectReader(io.BytesIO(data), len(data))
    assert reader.read() == data
    with pytest.raises(backup.BackupRefused):
        reader.verify(hashlib.sha256(b"other").hexdigest())



def test_pg_dump_url_is_split_into_libpq_variables_not_database_argument():
    database_url = (
        "postgresql://backup%40role:p%40ss%3Aword@ep-aqlyra.neon.tech:5432/"
        "aqlyra%2Dprod?sslmode=verify-full&sslrootcert=system&channel_binding=require&connect_timeout=11"
    )
    environment = backup._pg_dump_environment(database_url)
    assert environment == {
        "PGHOST": "ep-aqlyra.neon.tech",
        "PGPORT": "5432",
        "PGUSER": "backup@role",
        "PGPASSWORD": "p@ss:word",
        "PGDATABASE": "aqlyra-prod",
        "PGSSLMODE": "verify-full",
        "PGSSLROOTCERT": "system",
        "PGCHANNELBINDING": "require",
        "PGCONNECT_TIMEOUT": "11",
    }
    assert database_url not in environment.values()


@pytest.mark.parametrize("database_url", [
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=disable",
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=prefer",
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=require",
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=verify-ca",
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=verify-full&sslrootcert=relative.pem",
    "postgresql://backup:secret@db.example.test/aqlyra?unknown=1",
    "postgresql://backup:secret@db.example.test/aqlyra?sslmode=require&sslmode=disable",
    "https://db.example.test/aqlyra",
    "postgresql:///aqlyra",
    "postgresql://backup:secret@db.example.test/aqlyra#fragment",
])
def test_pg_dump_rejects_insecure_or_ambiguous_database_urls(database_url):
    with pytest.raises(backup.BackupRefused):
        backup._pg_dump_environment(database_url)


def test_pg_dump_docker_invocation_never_places_database_url_in_argv_or_container_env(
    monkeypatch, tmp_path,
):
    from unittest.mock import Mock, patch

    database_url = (
        "postgresql://backup:secret@ep-aqlyra.neon.tech:5432/aqlyra"
        "?sslmode=verify-full&sslrootcert=system&channel_binding=require"
    )
    monkeypatch.setenv("AQ_NEON_DATABASE_URL", database_url)
    monkeypatch.setenv("AQ_PG18_IMAGE", "postgres:18@sha256:" + ("a" * 64))
    process = Mock()
    process.stdout = io.BytesIO(b"synthetic dump")
    process.wait.return_value = 0
    process.poll.return_value = 0

    with patch.object(backup.subprocess, "Popen", return_value=process) as spawn:
        with patch.object(backup, "_age_encrypt_stream") as encrypt:
            backup._dump_pg18_to_encrypted_file(
                tmp_path / "database.dump.age", "age1" + "q" * 60,
                snapshot="00000003-0000001B-1",
            )

    command = spawn.call_args.args[0]
    docker_environment = spawn.call_args.kwargs["env"]
    assert database_url not in command
    assert "--snapshot=00000003-0000001B-1" in command
    assert "AQ_NEON_DATABASE_URL" not in docker_environment
    assert docker_environment["PGDATABASE"] == "aqlyra"
    assert docker_environment["PGPASSWORD"] == "secret"
    assert docker_environment["PGSSLMODE"] == "verify-full"
    assert docker_environment["PGSSLROOTCERT"] == "system"
    assert "-e" in command
    assert command[command.index("-e") + 1] == "PGCHANNELBINDING"
    encrypt.assert_called_once()


def test_optional_empty_offsite_endpoint_defaults_to_aws_s3(monkeypatch):
    values = {
        "GITHUB_ACTIONS": "true",
        "AQ_OFFSITE_BACKUP_ENABLED": "yes",
        "AQ_OFFSITE_BACKUP_CONFIRMED": "offsite-v1",
        "AQ_AGE_PUBLIC_RECIPIENT": "age1" + "q" * 60,
        "AQ_OFFSITE_BUCKET": "independent-backup-bucket",
        "AQ_SOURCE_BUCKET": "neon-private-source",
        "AQ_SOURCE_S3_ENDPOINT": "https://source.neon.example",
        "AQ_SOURCE_ACCESS_KEY_ID": "source-access",
        "AQ_SOURCE_SECRET_ACCESS_KEY": "source-secret",
        "AWS_ACCESS_KEY_ID": "destination-access",
        "AWS_SECRET_ACCESS_KEY": "destination-secret",
        "AQ_NEON_DATABASE_URL": "postgresql://backup:secret@db.example.test/aqlyra",
        "AQ_PG18_IMAGE": "postgres:18@sha256:" + ("b" * 64),
        "AQ_OFFSITE_ENDPOINT": "",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    assert backup._preflight() == (
        values["AQ_AGE_PUBLIC_RECIPIENT"],
        values["AQ_SOURCE_BUCKET"],
        values["AQ_OFFSITE_BUCKET"],
    )


def test_inventory_connection_uses_validated_tls_dsn_and_bounded_timeout():
    database_url = (
        "postgresql://backup%40role:p%40ss%3Aword@ep-aqlyra.neon.tech:5432/"
        "aqlyra%2Dprod?sslmode=verify-full&sslrootcert=system&channel_binding=require&connect_timeout=11"
    )
    kwargs = backup._psycopg_connection_kwargs(database_url)
    assert kwargs == {
        "host": "ep-aqlyra.neon.tech",
        "port": 5432,
        "user": "backup@role",
        "password": "p@ss:word",
        "dbname": "aqlyra-prod",
        "sslmode": "verify-full",
        "sslrootcert": "system",
        "channel_binding": "require",
        "connect_timeout": 11,
    }


def test_inventory_connection_refuses_dsn_without_secure_tls():
    with pytest.raises(backup.BackupRefused):
        backup._psycopg_connection_kwargs(
            "postgresql://backup:secret@db.example.test/aqlyra?sslmode=disable"
        )

def test_pg_dump_defaults_to_hostname_verified_system_ca():
    environment = backup._pg_dump_environment(
        "postgresql://backup:secret@db.example.test/aqlyra"
    )
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGSSLROOTCERT"] == "system"


@pytest.mark.parametrize("snapshot", ["", None, "--no-privileges", "bad; SELECT 1"])
def test_export_rejects_invalid_snapshot_before_spawning_process(tmp_path, snapshot):
    from unittest.mock import patch
    with patch.object(backup.subprocess, "Popen") as spawn:
        with pytest.raises(backup.BackupRefused, match="snapshot"):
            backup._dump_pg18_to_encrypted_file(tmp_path / "dump.age", "synthetic", snapshot=snapshot)
        spawn.assert_not_called()


def test_export_rejects_neon_pooler_before_opening_database(monkeypatch, tmp_path):
    from unittest.mock import patch
    monkeypatch.setenv("AQ_NEON_DATABASE_URL",
        "postgresql://backup:synthetic@ep-test-pooler.neon.tech/aqlyra?sslmode=verify-full")
    with patch("psycopg.connect") as connect:
        with pytest.raises(backup.BackupRefused, match="Direct database"):
            backup._dump_and_inventory(tmp_path / "dump.age", "synthetic")
        connect.assert_not_called()


def test_real_postgres_snapshot_and_rls_export_guard(monkeypatch, tmp_path):
    """Synthetic local test DB only: verify cross-connection snapshot and RLS denial."""
    from conftest import test_engine
    from sqlalchemy import text
    import psycopg
    from psycopg import sql

    url = test_engine.url
    # Never allow this integration test to connect to an external database.
    assert url.host in ("localhost", "127.0.0.1")
    assert url.database == "aqlyra_rag_ai_test"
    kwargs = dict(host=url.host, port=url.port or 5432, user=url.username,
                  password=url.password, dbname=url.database)
    monkeypatch.setenv("AQ_NEON_DATABASE_URL", "synthetic-test-only")
    monkeypatch.setattr(backup, "_psycopg_connection_kwargs", lambda _: kwargs)
    table = "offsite_probe_" + uuid4().hex
    with test_engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE public." + table + " (marker integer)")
        conn.exec_driver_sql("INSERT INTO public." + table + " VALUES (1)")
    observed = []
    try:
        def inventory(db):
            assert db.execute("SHOW transaction_isolation").fetchone()[0] == "repeatable read"
            assert db.execute("SHOW transaction_read_only").fetchone()[0] == "on"
            before = db.execute(sql.SQL("SELECT marker FROM public.{}").format(sql.Identifier(table))).fetchone()[0]
            with test_engine.begin() as writer:
                writer.execute(text("UPDATE public." + table + " SET marker=2"))
            return [before]

        def dump(output, recipient, *, snapshot):
            with psycopg.connect(**kwargs) as imported:
                imported.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                imported.execute(sql.SQL("SET TRANSACTION SNAPSHOT {}").format(sql.Literal(snapshot)))
                observed.append(imported.execute(
                    sql.SQL("SELECT marker FROM public.{}").format(sql.Identifier(table))
                ).fetchone()[0])

        monkeypatch.setattr(backup, "_load_cloud_inventory", inventory)
        monkeypatch.setattr(backup, "_dump_pg18_to_encrypted_file", dump)
        assert backup._dump_and_inventory(tmp_path / "dump.age", "synthetic") == [1]
        assert observed == [1]
        with test_engine.begin() as conn:
            assert conn.execute(text("SELECT marker FROM public." + table)).scalar_one() == 2
            conn.exec_driver_sql("ALTER TABLE public." + table + " ENABLE ROW LEVEL SECURITY")
        with pytest.raises(backup.BackupRefused, match="ownership/ACL"):
            backup._dump_and_inventory(tmp_path / "dump.age", "synthetic")
        assert observed == [1]
        # An existing policy is also unsafe when RLS is currently disabled.
        with test_engine.begin() as conn:
            conn.exec_driver_sql("CREATE POLICY probe ON public." + table + " USING (false)")
            conn.exec_driver_sql("ALTER TABLE public." + table + " DISABLE ROW LEVEL SECURITY")
        with pytest.raises(backup.BackupRefused, match="ownership/ACL"):
            backup._dump_and_inventory(tmp_path / "dump.age", "synthetic")
        assert observed == [1]
    finally:
        with test_engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE public." + table)
