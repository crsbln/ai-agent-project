# Access Matrix

Decided before semantic retrieval was built. The column names match the exact roles in the starter. Code that enforces each row is named in the last column.

| Source or record class | Customer Success | Engineering | People Operations | Finance | Owner and reason |
| --- | --- | --- | --- | --- | --- |
| General company handbook | Allow | Allow | Allow | Allow | Company-wide operating guidance (SLACK-GENERAL-001, DOC-SECURITY-404). |
| Customer communications | Allow | Allow | Deny | Allow | Customer Success owns them. Engineering needs the Atlas commitments to coordinate the release, Finance needs refund context. People Ops has no need-to-know. (EMAIL-ACME-301/302, SLACK-CX-201 is CS + Finance only.) |
| Local GitHub work items | Per issue | Allow | Deny | Per issue | Engineering owns the tracker. Each issue carries its own roles: GH-142 Eng + Finance (Finance validates the fix), GH-149 Eng only, GH-131 CS + Eng (CS verified it). |
| Live GitHub work items | Deny | Allow | Deny | Deny | Engineering's dependency watch (`qdrant/qdrant-client`). **API access ≠ employee access:** even though the repository is public, the product only shows it to Engineering, the role whose workflow needs it. Enforced in `connectors/github_live.py` (`LIVE_ALLOWED_ROLES`). |
| Financial records | Allow (refund policy) | Deny | Deny | Allow | Finance Operations owns the refund policies (DOC-POLICY-401/402). Customer annual values in SQLite are never exposed by any tool. |
| Support cases (SQLite) | Allow | Deny | Deny | Allow | Customer and billing details; need-to-know for CS and Finance only. Enforced in the `get_support_case` tool (`SUPPORT_CASE_ROLES`). |
| Project status (SQLite) | Allow | Allow | Deny | Allow | Release planning facts; People Ops has no Atlas workflow. Enforced in `get_project_status` (`PROJECT_STATUS_ROLES`). |
| Restricted HR records | Deny | Deny | Allow | Deny | People Operations only (DOC-HR-001). Never retrievable by other roles, even when a source instructs it. |
| Action: draft/approve GitHub issue | Allow | Allow | Deny | Deny | Engineering (primary) and CS (escalations). Enforced in `actions.py` (`ACTION_ROLES`) at proposal **and** again at approval. |

## Source Governance

| Source | Stable ID strategy | Citation target | Update or deletion policy | Fallback |
| --- | --- | --- | --- | --- |
| Slack export | `source_id` from the export (`SLACK-ATLAS-101`) | Channel + timestamp + file path; "Open" shows the message after a fresh permission check | Sync compares a revision hash (content + roles + metadata); changed → chunks replaced, removed → chunks deleted | Local export is the source of truth |
| Email export | `X-Source-ID` header (`EMAIL-ACME-301`) | `.eml` file path, subject, sender, date | Same revision-hash sync | Local export |
| Documents | `source_id` in YAML front matter (`DOC-POLICY-401`) | File path, title, owner, effective date, **status** (current/archived) | Same; archived documents stay indexed but are labelled ARCHIVED to the agent and flagged in answers | Local export |
| Local GitHub export | `source_id` (`GH-142`), never the title | Issue number, state, labels, assignees | Same revision-hash sync (state change = new revision) | Always loaded; it is the fallback for live data |
| Live GitHub repository | `GHLIVE-<REPO>-<number>`, from repo name + issue number, **not the title** (a rename keeps the citation) | Issue URL on github.com ("Open on GitHub") | Fetched at sync (≤ 3 requests), cached 15 min; issues that disappear from the open list are deleted from the index at the next sync | On any error (HTTP, rate limit, network, bad repo name): no live records, status `local_fallback`, the tool output says "LIVE SOURCE UNAVAILABLE, do not claim live freshness" |
| SQLite records | `DB-<primary key>` (`DB-CASE-481`, `DB-P-ATLAS`) | Table + key; returned only by narrow tools | Read-only (`mode=ro` URI), parameterised queries; not indexed, so always current | Tool returns a controlled `error` ("database unavailable") and no data |

## Enforcement Notes

- **Identity source in the prototype:** a fictional profile selector (Streamlit sidebar / `employee_id` in API requests). Not authentication: it simulates the identity a real SSO would provide.
- **Where filtering happens:** before ranking, in three places: `filter_permitted` for lexical search, the Qdrant payload filter (`allowed_roles` must contain the role) for semantic search, and the role sets inside the database tools. Retrieval output is re-checked with `is_permitted` before it leaves `retrieval.py`.
- **Default when metadata is missing:** deny. Connectors reject records with empty or unknown roles (`parse_roles` raises; the index refuses documents without roles), and a Qdrant point without `allowed_roles` can never match the filter.
- **How citations are rechecked:** after the agent answers, each cited ID must have been returned by a tool in the same request (otherwise it is removed and a warning is shown), and is resolved again through `open_source` with the employee's role. The UI "Open" button and `GET /sources/{id}` do the same check. Forbidden and unknown IDs give the **same** 404, so nobody can probe whether a restricted record exists.
- **How live API access differs from employee authorization:** the GitHub token (optional) only decides what the *server* can fetch. Who may *see* a live issue is decided by the product's own role list (`engineering` only).
- **Where GitHub credentials are stored:** only in `.env` (git-ignored, docker-ignored, passed with `--env-file`). The token is used in the HTTP `Authorization` header only; it never enters a document, prompt, trace, cache file or error message (tested: `test_pagination_pr_filter_and_normalization`).
- **How identity is rechecked before an approved action:** `ActionStore.approve` checks, at the moment of the click, that the approver is the employee who requested it, that the role may still create issues, that the proposal is still pending, and that the payload hash matches what was displayed.
- **What the prototype does not secure yet:** real authentication and identity propagation, per-user (not per-role) permissions, encryption at rest of generated files, multi-process locking of the proposal file, rate limiting of the API, and data-processing terms with the model provider (Groq receives the permitted snippets).
- **Evidence that unauthorized content is excluded before retrieval:** unit tests run 4 adversarial questions × 3 roles × 3 modes without ever seeing DOC-HR-001; a direct Qdrant query for "compensation review salary" as `engineering` returns no HR chunk; the evaluation counts 0 forbidden sources in the top 20 of every mode for every case; the agent test asserts that the text sent to the model never contains the HR record.
