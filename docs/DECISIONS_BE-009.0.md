# Decisions — BE-009.0, 11 December 2026

Consolidation of 12 discussion blocks. Product agreement recorded; details below flagged proposed/open where not expressly decided. No implementation approval inferred from design acceptance.

| Block | Accepted product direction | Specification |
|---|---|---|
| 1 architecture | one Hako, modular backend and existing queue/provider, human approval, deterministic logic | §28.5 |
| 2 personality | adaptive language, stable identity, no flattery | §6.2 |
| 3 objectivity | independent judgment even TL, evidence and self-correction | §6.2,18.14 |
| 4 memory | canonical facts, personal consent, two spaces, provenance, no private sharing | §18.12–13 |
| 5 adaptation | domain skills, no rating, strengths, voluntary additional learning and consent flow | §10.3–4 |
| 6 problems | evidence-based diagnosis, urgency, mini-dialogs, targeted follow-up/escalation | §6.3,18.13–14,19.10 |
| 7 Anti-Slop | verify outcome, no detector, prepare defense, external full prompts; hybrid direct help accepted at final block | §15.9,18.11,25.6 |
| 8 external AI | no direct third-party AI integrations at all, GigaChat only, role packages MVP | §1.7,15.9,43.7 |
| 9 coordination | Hako asks TL before initiating temporary group, members can request independently; inactive or resolved group closure requires TL choice | §21.2 |
| 10 budget | hide all quotas including TL, preserve functionality and honest unavailability, technical optimization delegated | §32.9,33.2 |
| 11 prompts | modular behavior, tests, feedback naturally, verify assertions and self | §32.9,38.12 |
| 12 final | hybrid assistant (small complete fix permitted, large task via external prompt); proceed to consolidated documentation | §18.11,28.5 |

## Specific decisions and clarifications
- HAKO-EXT-13–19: integration packages, no other AI providers/integration, user-controlled transfer. Initiative offer is proposed extension adopted in architecture.
- HAKO-PRO-16–35: temporary groups, context on creation, privacy, archive/reopen, adaptive inactivity, TL confirmation of issue/task then separate closure decision, members' independent creation. Duplicate prevention, limited metadata visibility and archive semantics are technical proposals. Silence never consent.
- HAKO-BUD-16–20: no quota counters or pre-exhaustion warnings for users including TL. Technical admins see aggregated stats; natural use while available, honest degradation. Internal priority/fairness/reserve mechanism proposed; numeric quotas not approved.
- HAKO-CORE-14–22: natural feedback, critical verification, own errors, no simulated checks, contextual depth, no automatic modification of core policies.
- Explicit distinction: participant preference doesn't need verification; technical claims do. Closure of conversation does not confirm task. Full external prompt is permitted; no direct connection or execution. Small concrete solution within Hako is allowed, even if it solves the narrow task.

## Open before respective implementation
1. Governance without TL: quorum/majority/tie/time-out/delegation, group lifecycle authority; prior unanimous proposal not ratified. No silence consent; block unauthorized action until decided.
2. Group history for late joining/leaving, TL metadata vs content ACL, archive access and reopen approval; no broad access by default.
3. Retention/delete/export, guest profile linking and evidence thresholds, privacy rules for technical admin telemetry; no raw prompt/secret logs.
4. Actual GigaChat model, allowed terms, token/quota/reset/usage and transport; credential rotation, exact BE008 Final docs HEAD and Aidar/Ragim coordination. No provider facts established by this delivery.
5. Exact SQL migrations/indices, endpoints, DTO/event names, context limits, package caps, fairness, reserve policy override, review thresholds; verify against repo and measure. No arbitrary numeric defaults committed beyond existing reported config.
6. Scope split P0-A/B and timing; exact behavior for task-specific messages and group visibility reviewed by frontend. Training beyond basic profile and advanced catalog verification P1; don't remove mandatory P0-B.
7. Complete final prompt text/validator schemas and behavioral evaluation corpus; draft examples are not production prompts. Confirm resulting 2.3 and review with team.
