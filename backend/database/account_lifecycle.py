"""Non-content deletion receipts and protected project archives."""

ACCOUNT_LIFECYCLE_SCHEMA = (
    """CREATE TABLE account_tombstones (
        user_id TEXT PRIMARY KEY NOT NULL,
        deleted_at INTEGER NOT NULL CHECK(deleted_at>0)
    )""",
    """CREATE TABLE project_sealed_archives (
        project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        sealed_at INTEGER NOT NULL CHECK(sealed_at>0)
    )""",
    """CREATE TRIGGER protected_archive_no_new_lead BEFORE INSERT ON project_memberships
       WHEN NEW.role='teamlead' AND NEW.state='active' AND EXISTS(
           SELECT 1 FROM project_sealed_archives WHERE project_id=NEW.project_id)
       BEGIN SELECT RAISE(ABORT,'protected project archive'); END""",
    """CREATE TRIGGER protected_archive_no_lead_change
       BEFORE UPDATE OF role,state,project_id ON project_memberships
       WHEN NEW.role='teamlead' AND NEW.state='active' AND EXISTS(
           SELECT 1 FROM project_sealed_archives WHERE project_id=NEW.project_id)
       BEGIN SELECT RAISE(ABORT,'protected project archive'); END""",
)
