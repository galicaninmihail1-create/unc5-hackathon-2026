# BE-009 — plan and acceptance gates

Status: BE-009.0 design consolidated; implementation NOT STARTED in this delivery. Based on BE-008 Final reports, not a new source audit. P0-A then P0-B; both mandatory. Do not change working code in this documentation step.

## Preflight (before BE-009.1)
- Confirm historical GigaChat credential revoked/rotated by owner, review usage, coordinate history cleanup with TL; no secret values in reports or blind force-push. Confirm remote branch and exact documentation HEAD of BE008 Final (implementation cc35d4e8987c77f17a9c6e10c268f331fb2c567d; last known published 0a67f4693839e4a3b5081f47438b7ee751db8925, not Final). Reconcile any rewritten SHA. No main merge or push without coordination.
- Read AGENTS.md, exact repository HEAD, current SPECIFICATION, API/OpenAPI, migration and queue code, BE008 Final regressions. Confirm agreed Aidar changes and audit fixes base; do not duplicate them. AUD006 Windows and remaining confirmed issues handled by Aidar; AUD010 normalization touches provider boundary, coordinate. CI/load/backup delivery separate; review actual diffs before merge; no assumption of Windows success.
- Agree Ragim transport boundary (auth, token refresh, TLS, base URL, errors, timeouts, supported model, usage). GigaChat 3 Ultra is user-reported, not verified; no actual quota or provider calls here. Test with fake provider first. Real credentials only secure local config. Confirm terms before public launch.
- Review this 2.3 draft with team, open questions, version and P0 split; preserve archived 2.2. Get frontend agreement on scope/events/DTO before dependent implementation.

| Stage | Scope | Gate before next stage |
|---|---|---|
| BE-009.1 | Existing queue extension, policy/prompt registry, context projection, validator, mandatory budget and ACL foundations | Old six operations pass, deny-by-default, no raw secrets, stale/revoked jobs rejected, atomic reserve, no calls in fake mode, migration/OpenAPI diff checked |
| BE-009.2 | Team/private chat, task context, message persistence, mini-dialog, memory consent, temporary groups under R-03, scoped invitations, admission periods, human decisions, archives and reopen | ACL tests incl. personal/group and mentor, event isolation, CAS/idempotency, revoke races, persistence, no third task chat; no autonomous lifecycle yet |
| BE-009.3 | Adaptive profile, tools/catalog foundation, diagnostic attempts, urgency signal, help strategy | Unknown vs declared vs evidence, privacy and voluntary-learning gates; no external execution, known aliases no model, task context reused; scheduler/escalation full in BE010 |
| BE-009.4 | Lazy task/starter/continuation/integration packages, prompt generation, report ingestion | Safe download, source manifest, versioned cache and selective invalidation, no secrets/unknown file claims, reports do not set done; defense package content completed in BE011 |
| BE-009.5 | Behavioral cross-flow and adversarial tests, Anti-Slop refinement | Hybrid small fix/full external prompt; sequential bypass, injection, conflict, private memory, human confirmation regressions. Real provider tests only if authorized |
| BE-009.6 | Fair queue, dynamic defense reserve, caching, instrumentation, bounded retries | Multi-user/project fairness, hard cap and reserve, known/unknown outcomes, zero quota disclosure, no unnecessary calls, quality comparison plan; actual provider performance separately measured |
| BE-009 Final | Consolidated regression, migration, API and coordination docs | Full offline suite and cross-platform status, real frontend/provider tests distinctly reported, audit/review, no false implementation claims |

BE-009.2E delivers manual lifecycle and authorization. BE010 reuses the same commands and cannot bypass human consent.

BE010: server scheduler, adaptive follow-up, cross-role risk, escalation, proactive group creation/closure proposals, summaries, replan and coordination. BE011: mentor, defense format/individual practice, actual readiness, final submission/archive. BE012: real end-to-end/permissions/security; preserve P0-B (guest, governance, own project, extended adaptive help and catalog, export etc.), then independent BE-FINAL-AUDIT/FIX/VERIFY. Do not declare BE009 Final to cover BE010/011.

## Task protocol for Codex
One stage per prompt; inspect before edits. Each prompt identifies base SHA, existing invariants, allowed files and exclusions, exact requirements/test IDs, desired contract/migration changes, acceptance and report. Never edit unrelated legacy AI, frontend, provider or Aidar files without agreement. Add regression tests before fix where applicable. Run targeted + full offline pytest, changed-file Ruff/format, pip check, git diff --check, migrations and OpenAPI compatibility; include actual commands/results, NOT RUN/BLOCKED reasons, changed files, commits, no invented test outputs. Retain prior BE008 fixes, no secret echo. Each stage local separate commits, no push/merge unless user authorizes. Source files and tests override report guesses; record disagreements rather than silently changing spec. Real provider and browser smoke separately authorized and evidenced. Update docs only after measured implementation.

## Acceptance limitations
No actual code run, GigaChat call, Codex invocation or git change in BE009.0. Exact tables/routes/limits not approved; define after source inspection. Real intellectual quality needs repeated evaluation on same model with comparable inputs; do not claim savings or effectiveness before data. Keep fallback available at every stage.
