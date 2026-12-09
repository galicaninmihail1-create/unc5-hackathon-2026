"""Schema additions for SQLite v3."""

IDENTITY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY NOT NULL,
        username TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY NOT NULL,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        expires_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at)",
    """CREATE TABLE IF NOT EXISTS project_memberships (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN ('teamlead', 'member', 'mentor')),
        UNIQUE(project_id, user_id)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_one_project_lead
       ON project_memberships(project_id) WHERE role = 'teamlead'""",
    "CREATE INDEX IF NOT EXISTS idx_memberships_user ON project_memberships(user_id, project_id)",
    """CREATE TABLE IF NOT EXISTS auth_attempts (
        bucket TEXT PRIMARY KEY NOT NULL,
        attempts INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_auth_attempts_expiry ON auth_attempts(expires_at)",
)
