"""Regression tests for the forward-only refresh-session schema bridge."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "c6d4a91e2f70_refresh_session_compatibility_bridge.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "refresh_session_compatibility_bridge",
    _MIGRATION,
)
assert _SPEC is not None and _SPEC.loader is not None
_migration = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_migration)


class _Inspector:
    def __init__(self, columns):
        self._columns = columns

    def get_columns(self, table_name):
        assert table_name == _migration._TABLE
        return self._columns


def _valid_columns():
    return [
        {
            "name": name,
            "type": expected_type,
            "nullable": nullable,
            "default": None,
        }
        for name, (expected_type, nullable)
        in _migration._EXPECTED_COLUMN_CONTRACT.items()
    ]


def _validate(columns):
    _migration._validate_column_contract(
        SimpleNamespace(dialect=postgresql.dialect()),
        _Inspector(columns),
    )


def test_existing_refresh_session_table_accepts_exact_column_contract():
    _validate(_valid_columns())


@pytest.mark.parametrize(
    ("column_name", "replacement_type"),
    [
        ("generation", sa.String(length=32)),
        ("expires_at", sa.String(length=64)),
        ("jti_hash", sa.String(length=32)),
    ],
)
def test_existing_refresh_session_table_rejects_wrong_column_types(
    column_name,
    replacement_type,
):
    columns = _valid_columns()
    target = next(item for item in columns if item["name"] == column_name)
    target["type"] = replacement_type

    with pytest.raises(RuntimeError, match=f"column {column_name} is incompatible"):
        _validate(columns)


@pytest.mark.parametrize(
    ("column_name", "nullable"),
    [
        ("generation", True),
        ("jti_hash", True),
        ("consumed_at", False),
        ("revoked_at", False),
    ],
)
def test_existing_refresh_session_table_rejects_wrong_nullability(
    column_name,
    nullable,
):
    columns = _valid_columns()
    target = next(item for item in columns if item["name"] == column_name)
    target["nullable"] = nullable

    with pytest.raises(RuntimeError, match=f"column {column_name} is incompatible"):
        _validate(columns)
