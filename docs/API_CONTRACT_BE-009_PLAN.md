# API contract change plan — not implemented

Baseline: OPENAPI_BE-008_FINAL.json, API.md from user materials. Actual contract copied in `baseline/`; do not overwrite with hypothetical endpoints. Existing 120 paths, 143 operations, 231 schemas per file/report. Proposed groups, not URLs or DTO commitments.

| Group | Proposed operations | Permission/version requirements |
|---|---|---|
| Conversations | list allowed threads, page history, send message, task context | actual actor from session; team/private/group ACL, cursor and idempotency |
| Questions | list pending, respond free text or allowlisted option, snooze | recipient only, current source/version, no implied consent |
| Personal memory | list, propose, accept/reject/edit/delete | owner, consent, provenance, no shared projection |
| Groups | create proposal, invitations/decisions, scoped history, close/archive, reopen | two explicit independent consents for creation/reopening, unanimous close, separate membership periods and moderation hold; no task completion side effect |
| Diagnostics/tools | record attempt, report accessible resource, choose help | scoped to task/actor, declared vs verified, no external credentials |
| Packages | request/status/list/download/regenerate | source and rights revision, stale status, safe manifest, scoped download |
| Defense | format proposal/decision, materials, practice | TL/authorized approval, personal practice private, BE011 |
| AI status | reuse job state, safe error/retry | no quota counts/thresholds even TL; no raw provider errors/secret payload |

Preserve existing cookie/CSRF and Origin, version/idempotency patterns, error envelope. All writes authorize and validate on server; cursor/snapshot/event source and permission revocation rechecked. Never publish private metadata in common channels. Determine payload caps, rate limiting, event types and read-model compatibility before implementing. API and machine OpenAPI diff produced only from actual code. No endpoints added to baseline. Frontend contract review mandatory for every new group.
