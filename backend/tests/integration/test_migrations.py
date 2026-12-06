import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app.db.base import Base
from tests.integration.conftest import alembic_config


@pytest.fixture
def engine(test_db_url):
    e = create_engine(test_db_url)
    yield e
    e.dispose()


def test_tables_and_constraints_exist(engine):
    insp = inspect(engine)
    assert {"calls", "conversation_events", "alembic_version", "evaluations", "findings",
            "evaluation_findings"} <= set(insp.get_table_names())
    assert {u["name"] for u in insp.get_unique_constraints("findings")} == {"uq_findings_call_id_fingerprint"}
    assert {u["name"] for u in insp.get_unique_constraints("evaluations")} == {"uq_evaluations_call_id_input_hash"}
    uniques = {u["name"] for u in insp.get_unique_constraints("conversation_events")}
    assert uniques == {
        "uq_conversation_events_call_id_event_id",
        "uq_conversation_events_call_id_sequence",
        "uq_conversation_events_call_id_idempotency_key",
    }
    assert {u["name"] for u in insp.get_unique_constraints("calls")} == {
        "uq_calls_source_external_call_id"
    }
    (fk,) = insp.get_foreign_keys("conversation_events")
    assert fk["options"]["ondelete"] == "RESTRICT"
    assert {c["name"] for c in insp.get_check_constraints("calls")} == {
        "ck_calls_status_valid", "ck_calls_ended_after_started", "ck_calls_terminal_status_has_end",
    }


def test_started_at_is_nullable(engine):
    cols = {c["name"]: c for c in inspect(engine).get_columns("calls")}
    assert cols["started_at"]["nullable"] is True
    assert cols["ended_at"]["nullable"] is True


def test_models_match_migrated_schema_no_drift(engine):
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_downgrade_then_upgrade_roundtrip(engine, test_db_url):
    cfg = alembic_config(test_db_url)
    try:
        command.downgrade(cfg, "base")
        assert "calls" not in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'conversation_events_forbid_mutation'")
            ).scalar() == 0
            assert conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'calls_guard_lifecycle'")
            ).scalar() == 0
            assert conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'audit_records_forbid_mutation'")
            ).scalar() == 0
    finally:
        command.upgrade(cfg, "head")
    assert "conversation_events" in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0003"


def test_app_startup_does_not_migrate(test_db_url):
    # Migration state is untouched by creating/starting the app.
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.integration.conftest import make_settings

    e = create_engine(test_db_url)
    with e.connect() as conn:
        before = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    with TestClient(create_app(make_settings(test_db_url))):
        pass
    with e.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == before
    e.dispose()
