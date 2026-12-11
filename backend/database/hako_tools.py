"""Private per-membership self-reports about tool availability."""

TOOL_PROFILE_SCHEMA = (
    """CREATE TABLE hako_tool_profiles (
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        membership_epoch INTEGER NOT NULL,
        tool_id TEXT NOT NULL,
        availability TEXT NOT NULL CHECK(availability IN ('available','unavailable','unknown')),
        access TEXT NOT NULL CHECK(access IN ('free','paid','unknown')),
        version INTEGER NOT NULL CHECK(version>0),
        recorded_at INTEGER NOT NULL,
        PRIMARY KEY(member_id,membership_epoch,tool_id)
    )""",
)
