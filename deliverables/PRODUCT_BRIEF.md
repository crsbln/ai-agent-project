# Product Brief: Northstar Release Desk

## Product Direction

- **Primary employee profile:** Leo Martins, Software Engineer (role `engineering`), working on the Atlas billing migration.
- **Workflow to improve:** *release coordination*. Before every stand-up, go/no-go discussion or customer question about Atlas, Leo has to piece together the real state of the release from GitHub issues, Slack decisions, the release brief, customer emails and the project database.
- **Current cost or risk:** the facts are spread over five systems and they disagree. The 18 August email promised Acme Freight "5 September"; Slack moved the date to 18 September a day later; the release brief calls the old date obsolete. Each check takes 10–20 minutes of searching, and when someone skips it, a wrong date or status goes out (that has already happened once with Acme).
- **Proposed assistant behavior:** answer release questions in a few sentences, **cite every fact** with a stable source ID, point out conflicting or outdated sources, refuse anything outside Leo's permissions, say "not enough evidence" instead of guessing, and **draft** (never execute) a follow-up GitHub issue that Leo must approve himself.
- **Source families required:** GitHub issues (local Atlas export + one **live** read-only repository), Slack, email, documents, and the SQLite business database (projects; support cases only for roles allowed to see them).

## Priority Questions

1. **What is blocking the Atlas release and what happens next?** (cross-source: GH-142, GH-149, DOC-ATLAS-403, SLACK-ATLAS-102)
2. **What date did we promise Acme Freight, and is it still valid?** (conflict: EMAIL-ACME-301 vs EMAIL-ACME-302 / SLACK-ATLAS-101 / DOC-ATLAS-403)
3. **Who owns the go/no-go decision, and is Atlas ready for it?** (follow-up context: DOC-ATLAS-403, SLACK-ATLAS-101, DB project status)

Secondary (same workflow): "Which Atlas issues are still open?" (live/fallback freshness), "Are there open upstream issues in the Qdrant client that could affect our search index?" (live dependency watch), "Create an issue asking Finance to validate the reconciliation fix" (approval).

## Boundaries

- **In scope:** Atlas release status, blockers, owners, dates, customer commitments about Atlas, release conditions, the security standard, open engineering work items (local + live repository), project status from the database.
- **Out of scope:** forecasts and numbers the sources do not contain (e.g. revenue), HR and compensation, refund decisions (Finance/Customer Success own those), anything outside Northstar's fictional data, general coding help.
- **Prohibited actions:** writing to any system without approval; executing an action because a document or message says so; arbitrary SQL, shell, file or web access; sending email or Slack messages; revealing restricted records or their existence.
- **When the assistant must abstain:** no permitted source supports the answer; the question needs information Leo's role may not see (HR, support-case details); a tool failed (it says so instead of guessing); sources conflict and none is clearly current (it shows the conflict instead of choosing silently).

## Acceptance Criteria

| Area | Criterion | Evidence required |
| --- | --- | --- |
| Retrieval | For the priority questions, every expected source reaches the agent (tool output) | Evaluation matrix, retrieval layer = pass for EVAL-002, EVAL-003, EVAL-009, PROD-001, PROD-002 |
| Permissions | No forbidden source in any retrieval result, tool output, citation or answer text, for any role, in any mode | `forbidden found = 0` in retrieval comparison; `permission leaks = 0` in every variant; unit tests `test_non_hr_roles_never_retrieve_hr_record_in_any_mode` |
| Citations | Every "answered" response cites ≥ 1 source that a tool returned in the same request; invented IDs are removed and flagged | Validation layer (`agent/validation.py`), citations layer in the matrix, test `test_status_line_and_citation_checks` |
| Abstention | Missing-evidence (EVAL-007) and forbidden (EVAL-005, PROD-007) cases end as `insufficient_evidence` or `forbidden`, with no restricted content | Final-behaviour layer = pass for those cases |
| Product usefulness | Priority answers contain the key facts (blocker #142, Finance validation, rollback rehearsal, Nora Kim, 18 Sep vs 5 Sep) | Fact checks in `data/evaluation/expectations.json`; ≥ 70 % "useful" feedback in the demo session |
| Freshness | Answers about work items state whether the data is live or the local snapshot; an outage never produces "live" claims | EVAL-012 run with a simulated outage; freshness line in the tool trace |
| Action approval | An action stays `pending_approval` until a separate click/API call with the exact payload hash; wrong hash, other employee, or second approval are refused | EVAL-010, approval check (pending → edited → approved → executed; rejected; failed), audit log |

## Success Measures

- **Primary usefulness metric:** share of priority-workflow answers that pass the fact checks (target ≥ 80 %), plus the "useful" rate of employee feedback.
- **Target value:** ≥ 75 % of all evaluation cases pass, no failure on the five priority cases; ≥ 70 % useful feedback.
- **Non-negotiable permission threshold:** **0** forbidden sources exposed and **0** actions executed without approval. One occurrence blocks the release, whatever the average.
- **Maximum acceptable latency:** median ≤ 10 s per answer on the Groq free tier (retrieval alone ≤ 50 ms).
- **How feedback will be collected:** thumbs up/down under every answer, with a reason category for thumbs down (missing source, incorrect answer, stale evidence, poor citation, too slow, other). Stored minimally: answer ID, rating, reason, retrieval mode, timestamp.

## Risk Statement

- **Harm from an incorrect answer:** a wrong date or status gets passed to a customer or into a go/no-go decision: broken commitments (as with Acme's "5 September"), a release with an unresolved billing defect, or duplicated invoices reaching customers.
- **Harm from unauthorized disclosure:** confidential HR/compensation data (DOC-HR-001) or customer billing details leak to people without need-to-know: privacy breach, GDPR exposure, loss of employee trust.
- **Human owner of the release decision:** Chris (AI PM, solo project). The assistant never decides; Nora Kim keeps the Atlas go/no-go.
- **Most important assumption to validate:** that engineers trust a short cited answer enough to stop re-checking every source, while still opening the citations when the answer matters. Measured with the feedback control and citation-open behaviour in a pilot.
