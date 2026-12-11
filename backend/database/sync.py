"""Additive v14 storage and transactional change markers for project synchronization."""

SYNC_SCHEMA = (
    """CREATE TABLE sync_secret (
        id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL
    )""",
    "INSERT INTO sync_secret VALUES (1,randomblob(32))",
    """CREATE TABLE sync_pending (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, object_id TEXT, version INTEGER, actor_id TEXT,
        subject_id TEXT, detail TEXT
    )""",
    """CREATE TABLE sync_channels (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        channel TEXT NOT NULL, position INTEGER NOT NULL,
        PRIMARY KEY(project_id,channel)
    )""",
    """CREATE TABLE sync_events (
        ordinal INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        channel TEXT NOT NULL, position INTEGER NOT NULL,
        kind TEXT NOT NULL, object_id TEXT, version INTEGER, actor_id TEXT,
        occurred_at TEXT NOT NULL, areas TEXT NOT NULL CHECK(json_valid(areas)),
        UNIQUE(project_id,channel,position)
    )""",
    """CREATE TABLE sync_membership_epochs (
        membership_id TEXT PRIMARY KEY NOT NULL
            REFERENCES project_memberships(id) ON DELETE CASCADE,
        version INTEGER NOT NULL
    )""",
    """CREATE TABLE sync_observations (
        project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        states TEXT NOT NULL CHECK(json_valid(states))
    )""",
    """CREATE TABLE work_focus (
        membership_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        task_id TEXT, version INTEGER NOT NULL, updated_at TEXT NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE TABLE work_focus_receipts (
        membership_id TEXT NOT NULL REFERENCES work_focus(membership_id) ON DELETE CASCADE,
        request_key TEXT NOT NULL, input TEXT NOT NULL, receipt TEXT NOT NULL,
        PRIMARY KEY(membership_id,request_key)
    )""",
    """CREATE TABLE notification_clock (
        user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        position INTEGER NOT NULL
    )""",
    """CREATE TABLE notification_settings (
        user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        disabled TEXT NOT NULL CHECK(json_valid(disabled)),
        frequency TEXT NOT NULL CHECK(frequency IN ('individual','grouped')),
        version INTEGER NOT NULL
    )""",
    """CREATE TABLE notifications (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        membership_id TEXT NOT NULL, epoch INTEGER NOT NULL,
        event_id TEXT NOT NULL, activity INTEGER NOT NULL, kind TEXT NOT NULL,
        severity TEXT NOT NULL CHECK(severity IN ('info','warning','high','critical')),
        object_id TEXT, task_id TEXT, basis TEXT NOT NULL, created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, read_at TEXT, group_key TEXT, event_count INTEGER NOT NULL,
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX notification_recipient ON notifications(membership_id,epoch,activity DESC)",
    """CREATE UNIQUE INDEX notification_group ON notifications(membership_id,epoch,group_key)
        WHERE group_key IS NOT NULL AND read_at IS NULL""",
    """CREATE TABLE notification_sources (
        event_id TEXT NOT NULL,
        membership_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, PRIMARY KEY(event_id,membership_id,kind)
    )""",
    """CREATE TRIGGER sync_member_update AFTER UPDATE OF state,role ON project_memberships
       WHEN OLD.state IS NOT NEW.state OR OLD.role IS NOT NEW.role
       BEGIN
         INSERT INTO sync_membership_epochs VALUES (NEW.id,1)
         ON CONFLICT(membership_id) DO UPDATE SET version=version+1;
       END""",
    """CREATE TRIGGER sync_reviewer_update AFTER UPDATE OF data ON tasks
       WHEN json_extract(OLD.data,'$.reviewer_membership_id')
         IS NOT json_extract(NEW.data,'$.reviewer_membership_id')
       BEGIN
         INSERT INTO sync_membership_epochs
         SELECT id,1 FROM project_memberships
         WHERE project_id=NEW.project_id AND role='mentor'
           AND id IN (json_extract(OLD.data,'$.reviewer_membership_id'),
                      json_extract(NEW.data,'$.reviewer_membership_id'))
         ON CONFLICT(membership_id) DO UPDATE SET version=version+1;
       END""",
)


def _mark(name: str, action: str, table: str, select: str, when: str = "") -> str:
    predicate = f"WHEN {when}" if when else ""
    return f"""CREATE TRIGGER sync_{name} AFTER {action} ON {table} {predicate}
        BEGIN INSERT INTO sync_pending
        (project_id,kind,object_id,version,actor_id,subject_id,detail)
        SELECT {select}; END"""


MARKERS = (
    _mark(
        "project_create",
        "INSERT",
        "projects",
        "NEW.id,'project_created',NEW.id,NULL,NULL,NULL,NULL",
    ),
    _mark(
        "project_update",
        "UPDATE OF data",
        "projects",
        "NEW.id,'project_changed',NEW.id,json_extract(NEW.data,'$.event_version'),NULL,NULL,NULL",
        "OLD.data IS NOT NEW.data",
    ),
    _mark(
        "history",
        "INSERT",
        "membership_events",
        """NEW.project_id,NEW.kind,
        coalesce(json_extract(NEW.details,'$.task_id'),json_extract(NEW.details,'$.milestone_id'),
                 json_extract(NEW.details,'$.requirement_id'),json_extract(NEW.details,'$.member_id'),
                 json_extract(NEW.details,'$.plan_id'),json_extract(NEW.details,'$.revision_id')),
        json_extract(NEW.details,'$.version'),NEW.actor_id,NULL,NULL""",
        """NEW.kind LIKE 'plan_task_%' OR NEW.kind IN ('team_confirmed','membership_approved',
            'membership_requested','membership_left','membership_removed','ownership_transferred',
            'plan_approved','milestone_confirmed','requirement_verification_recorded',
            'invitation_created','invitation_revoked','task_assigned','task_assignment_ended')""",
    ),
    _mark(
        "case",
        "INSERT",
        "case_versions",
        "NEW.project_id,'case_candidate',NEW.id,NEW.version,NEW.author_id,NULL,NULL",
    ),
    _mark(
        "requirements",
        "INSERT",
        "requirement_revisions",
        """NEW.project_id,
        'requirements_'||NEW.kind,NEW.id,NEW.draft_version,NEW.author_id,NULL,NULL""",
    ),
    _mark(
        "launch",
        "INSERT",
        "launch_versions",
        """NEW.project_id,
        'launch_'||NEW.kind||'_'||NEW.state,NEW.id,NEW.version,NEW.author_id,NULL,NEW.phase""",
    ),
    _mark(
        "plan_draft",
        "INSERT",
        "plan_versions",
        "NEW.project_id,'plan_draft',NEW.id,NEW.version,NEW.author_id,NULL,NULL",
        "NEW.state='draft'",
    ),
    _mark(
        "assignment_add",
        "INSERT",
        "task_assignments",
        "NEW.project_id,'assignment_changed',NEW.task_id,NEW.version,NULL,NEW.membership_id,NULL",
        "EXISTS (SELECT 1 FROM plan_tasks WHERE task_id=NEW.task_id AND project_id=NEW.project_id)",
    ),
    _mark(
        "assignment_change",
        "UPDATE",
        "task_assignments",
        "NEW.project_id,'assignment_changed',NEW.task_id,NEW.version,NULL,NEW.membership_id,NULL",
        """OLD.version IS NOT NEW.version AND EXISTS
             (SELECT 1 FROM plan_tasks WHERE task_id=NEW.task_id AND project_id=NEW.project_id)""",
    ),
    _mark(
        "skill_insert",
        "INSERT",
        "skill_profiles",
        """m.project_id,'skills_changed',
        NEW.membership_id,NEW.version,NULL,NULL,NULL FROM project_memberships m
        WHERE m.id=NEW.membership_id AND m.state='active'""",
    ),
    _mark(
        "skill_update",
        "UPDATE",
        "skill_profiles",
        """m.project_id,'skills_changed',
        NEW.membership_id,NEW.version,NULL,NULL,NULL FROM project_memberships m
        WHERE m.id=NEW.membership_id AND m.state='active'""",
        "OLD.version IS NOT NEW.version",
    ),
    _mark(
        "avatar_insert",
        "INSERT",
        "avatar_profiles",
        """m.project_id,'avatar_changed',
        m.id,NEW.version,NEW.user_id,NULL,NULL FROM project_memberships m
        WHERE m.user_id=NEW.user_id AND m.state='active'""",
    ),
    _mark(
        "avatar_update",
        "UPDATE",
        "avatar_profiles",
        """m.project_id,'avatar_changed',
        m.id,NEW.version,NEW.user_id,NULL,NULL FROM project_memberships m
        WHERE m.user_id=NEW.user_id AND m.state='active'""",
        "OLD.version IS NOT NEW.version",
    ),
    _mark(
        "tech_insert",
        "INSERT",
        "technical_revisions",
        """NEW.project_id,
        'technical_'||NEW.kind||'_'||NEW.state,NEW.resource_id,NEW.version,NEW.author_id,NEW.id,NULL""",
    ),
    _mark(
        "tech_update",
        "UPDATE OF state",
        "technical_revisions",
        """NEW.project_id,
        'technical_'||NEW.kind||'_approved',NEW.resource_id,NEW.version,NEW.approved_by,NEW.id,
        json_extract(NEW.approval_input,'$.outcome')""",
        "OLD.state IS NOT NEW.state AND NEW.state='approved'",
    ),
    _mark(
        "job_insert",
        "INSERT",
        "ai_jobs",
        """NEW.project_id,'hako_'||NEW.state,NEW.id,NULL,
        NEW.actor_id,json_extract(NEW.input,'$.task_id'),NEW.operation""",
        "NEW.operation<>'conversation'",
    ),
    _mark(
        "job_update",
        "UPDATE OF state",
        "ai_jobs",
        """NEW.project_id,'hako_'||NEW.state,NEW.id,NULL,
        NEW.actor_id,json_extract(NEW.input,'$.task_id'),NEW.operation""",
        "OLD.state IS NOT NEW.state AND NEW.operation<>'conversation'",
    ),
    _mark(
        "proposal_insert",
        "INSERT",
        "ai_proposals",
        """NEW.project_id,'hako_proposal_ready',NEW.id,NULL,
        j.actor_id,json_extract(j.input,'$.task_id'),j.operation
        FROM ai_jobs j WHERE j.id=NEW.job_id""",
        "NEW.validation_status='valid' AND NEW.review_status='pending'",
    ),
    _mark(
        "proposal_update",
        "UPDATE OF review_status",
        "ai_proposals",
        """NEW.project_id,
        'hako_proposal_decided',NEW.id,NULL,NEW.reviewer_id,json_extract(j.input,'$.task_id'),
        j.operation FROM ai_jobs j WHERE j.id=NEW.job_id""",
        "OLD.review_status IS NOT NEW.review_status",
    ),
)
