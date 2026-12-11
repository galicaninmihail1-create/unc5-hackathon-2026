"""Private appointments and decisions on discussion moderation."""

DISPUTE_SCHEMA = (
    """CREATE TABLE discussion_dispute_reviews (
        dispute_id TEXT PRIMARY KEY NOT NULL
            REFERENCES discussion_moderation(id) ON DELETE CASCADE,
        candidate_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        candidate_epoch INTEGER NOT NULL,
        proposed_by TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version>0),
        party_approved INTEGER NOT NULL DEFAULT 0 CHECK(party_approved IN (0,1)),
        candidate_accepted INTEGER NOT NULL DEFAULT 0 CHECK(candidate_accepted IN (0,1)),
        verdict TEXT CHECK(verdict IN ('justified','unjustified','insufficient')),
        rationale TEXT
    )""",
    """CREATE TABLE discussion_dispute_requests (
        dispute_id TEXT NOT NULL REFERENCES discussion_moderation(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY(dispute_id,user_id,request_key)
    )""",
)
