from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app

CSRF = {"X-Hakai-CSRF": "1"}
CREDENTIALS = {"username": "fixture_owner", "password": "fixture-password-for-tests"}


@contextmanager
def authenticated_client(app, **kwargs):
    with TestClient(app, base_url="https://testserver", headers=CSRF, **kwargs) as client:
        response = client.post(
            "/api/v1/auth/register", json=CREDENTIALS | {"display_name": "Fixture owner"}
        )
        if response.status_code == 409:
            response = client.post("/api/v1/auth/login", json=CREDENTIALS)
        assert response.status_code in {200, 201}, response.text
        yield client


@pytest.fixture
def settings(tmp_path):
    return Settings(database_path=str(tmp_path / "test.sqlite3"))


@pytest.fixture
def client(settings):
    with authenticated_client(create_app(settings)) as client:
        yield client


@pytest.fixture
def project(client):
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "ИИ-тренер",
            "description": "Помощник студенческой команды",
            "team": [{"name": "Денис", "role": "backend"}, {"name": "Айдар", "role": "backend"}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def drop_scoped_usage(conn):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_usage)")}
    for index in ("ai_usage_project_day", "ai_usage_actor_day"):
        conn.execute(f"DROP INDEX IF EXISTS {index}")
    for field in ("charged_project_id", "charged_actor_id", "charged_defense"):
        if field in columns:
            conn.execute(f"ALTER TABLE ai_usage DROP COLUMN {field}")


def drop_problem_merges(conn):
    conn.execute("DROP VIEW IF EXISTS problem_identity")
    conn.execute("DROP TABLE IF EXISTS problem_merges")


def drop_group_dialogue(conn):
    conn.execute("DROP VIEW IF EXISTS current_task_reviewers")
    triggers = conn.execute(
        "SELECT name FROM sqlite_schema WHERE type='trigger' AND name GLOB 'privacy_*'"
    ).fetchall()
    for (name,) in triggers:
        conn.execute(f'DROP TRIGGER "{name}"')
    for table in (
        "mentor_overviews",
        "mentor_question_aliases",
        "retained_history_proofs",
        "privacy_revocations",
        "security_audit",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    if any(row[1] == "external_seal" for row in conn.execute("PRAGMA table_info(ai_jobs)")):
        conn.execute("ALTER TABLE ai_jobs DROP COLUMN external_seal")
    for table in (
        "external_processing_receipts",
        "discussion_review_actions",
        "discussion_admission_bases",
        "mentor_feedback_marks",
        "mentor_feedback",
        "package_receipts",
        "presentation_choice",
        "practice_actions",
        "practice_sessions",
        "direction_profiles",
        "support_actions",
        "work_support",
        "addressed_access",
        "route_revisions",
        "work_review_schedule",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("DROP TABLE IF EXISTS discussion_answer_jobs")
    for table in ("discussion_messages", "discussion_proposals"):
        if any(row[1] == "is_hako" for row in conn.execute(f"PRAGMA table_info({table})")):
            conn.execute(f"ALTER TABLE {table} DROP COLUMN is_hako")


def drop_chat_schema(conn):
    """Remove chat and dialogue objects to simulate an older on-disk database."""
    for name in (
        "protected_archive_no_new_lead",
        "protected_archive_no_lead_change",
        "chat_admit_new_member",
        "chat_readmit_member",
        "chat_task_insert",
        "chat_task_update",
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    drop_scoped_usage(conn)
    drop_problem_merges(conn)
    drop_group_dialogue(conn)
    if any(row[1] == "conversation" for row in conn.execute("PRAGMA table_info(ai_usage)")):
        conn.execute("ALTER TABLE ai_usage DROP COLUMN conversation")
    for name in (
        "project_outcomes",
        "guest_identities",
        "project_sealed_archives",
        "account_tombstones",
        "hako_actor_turns",
        "hako_queue_turns",
        "personal_data_transfers",
        "personal_data_exports",
        "defense_records",
        "mentor_questions",
        "hako_tool_profiles",
        "external_processing_requests",
        "external_processing_consents",
        "governance_commands",
        "governance_delegations",
        "governance_consents",
        "governance_ballots",
        "governance_proposals",
        "project_governance",
        "problem_recurrences",
        "discussion_dispute_materials",
        "discussion_dispute_settlements",
        "discussion_dispute_rounds",
        "discussion_dispute_requests",
        "discussion_dispute_reviews",
        "hako_diagnostic_attempts",
        "discussion_result_audience",
        "discussion_result_sources",
        "discussion_results",
        "discussion_excerpt_recipients",
        "discussion_excerpt_grants",
        "discussion_messages",
        "discussion_moderation",
        "discussion_commands",
        "discussion_ballots",
        "discussion_proposals",
        "discussion_periods",
        "discussions",
        "chat_mini_actions",
        "chat_mini_questions",
        "chat_team_answer_basis",
        "hako_memory_decisions",
        "hako_memory_revisions",
        "chat_answer_jobs",
        "chat_messages",
        "chat_threads",
        "chat_admissions",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {name}")


def drop_sync_schema(conn):
    """Remove v14 objects when a test deliberately simulates a pre-v14 schema."""
    from backend.database.sync import SYNC_SCHEMA

    drop_chat_schema(conn)
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name GLOB 'sync_*'"
    ).fetchall():
        conn.execute(f'DROP TRIGGER "{name}"')
    for ddl in reversed(SYNC_SCHEMA):
        if ddl.startswith("CREATE TABLE "):
            name = ddl.split()[2]
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
