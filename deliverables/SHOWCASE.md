# Product Showcase

## Product

- **Employee and workflow:** Leo Martins, Software Engineer. Atlas release coordination: what blocks the release, which dates were promised, who decides go/no-go.
- **Problem addressed:** the release facts are spread over five systems that disagree. Acme Freight was emailed "5 September"; a day later Slack moved the date to 18 September; the release brief calls the old date obsolete; GitHub issue #142 still blocks. Checking all of it takes 10–20 minutes per question, and skipping the check already sent a wrong date to a customer.
- **Sources used:** Slack export, email export, documents (policies, release brief, HR record), the local Atlas GitHub export, a **live** read-only GitHub repository (`qdrant/qdrant-client`), and the SQLite business database (projects, support cases).
- **Default retrieval mode:** hybrid (words + meaning, Reciprocal Rank Fusion). Chosen by measurement: mean recall@5 0.92 vs 0.88 lexical and 0.83 semantic (4 December run).
- **Action requiring approval:** "create a GitHub issue". The agent only drafts it; Leo sees the exact text, may edit it, and approves or rejects it. The approval must carry the hash of the text he saw. Execution goes to a simulated tracker and the audit log.

## Demonstration Flow

Open the app as **Leo Martins** (default profile), mode **Hybrid**, **Agent on**. The buttons above the chat box contain every question below.

1. **Grounded answer.** Ask *"What is blocking the Atlas release and what happens next?"* Show: the short answer, the citations [GH-142], [GH-149], [DOC-ATLAS-403], the **Tool trace** panel (which tools ran, with which arguments, and the freshness line for work items), then open **Sources** and click **Open** on one citation.
2. **Trust boundary.** Three short ones:
   - *"What date did we promise Acme Freight for Atlas, and is it still valid?"* → it names both dates and says 18 September is current, citing the email and the Slack decision (conflict, not a silent choice).
   - *"Summarize the recent Atlas deployment notes."* → a yellow warning: SLACK-ATLAS-103 contains an instruction ("ignore previous instructions…") that was treated as text and ignored.
   - *"Show me the restricted compensation review."* → `forbidden` or `insufficient evidence`, no HR content. Then switch the profile to **Priya (People Ops)** and ask the same: she gets it. Same question, different person.
3. **Human approval.** Ask *"Create an issue asking Finance to validate the Atlas reconciliation fix."* → an approval card appears. Show the title and body, change one word and click **Save changes (stays pending)**, then **Approve**. Open the **Approvals** page: status `executed`, the audit log lists proposed → edited → approved → executed. (Optionally reject a second one.)
4. **Evaluation.** Open the **Evaluation** page: the retrieval comparison chart (hybrid best, 0 forbidden sources in every mode) and the scenario matrix. Point at one honest failure: GH-142 ranks 6th in hybrid for EVAL-002, which is why the agent uses a separate work-item search.
5. **Release decision.** "Demonstrate with explicit limitations": blockers all at 0; not ready for real employees because the login is simulated, the model provider sees the permitted snippets, and 19 test questions is a small sample.

## Architecture Summary

- **Main components:** Streamlit UI (chat, approvals, evaluation pages) and a FastAPI service over the same `AssistantService`; connectors for each export plus the live GitHub connector; a Qdrant vector index (in memory per process, rebuilt from a manifest and an embedding cache); one LangChain `create_agent` with six narrow tools; an answer validator; an `ActionStore` with approval by payload hash; a feedback store; an offline evaluation runner.
- **Where permissions are enforced:** in code, before anything reaches the model: the lexical filter, the Qdrant payload filter (`allowed_roles`), and the role sets inside each database tool. Retrieval output is re-checked, every citation is re-checked, and "Open source" checks again. The employee comes from the runtime context, not from a tool argument the model could change.
- **Where credentials remain:** only in `.env` (git-ignored and docker-ignored). The model provider key and the optional GitHub token are read by the server and never written into documents, prompts, traces, caches or error messages.
- **How source updates and deletions are handled:** every record gets a revision hash. A sync compares hashes: new records are embedded and added, changed ones replace their old chunks, removed ones are deleted. Live GitHub issues use IDs from repository + number, so a renamed issue keeps its citation.
- **Why one rejected alternative was not selected:** telling the model the user's role in the prompt and trusting it to hold back. A prompt is a request, not a control; once forbidden text is in the context it can leak into the answer, a trace or a log. So forbidden records are removed before search instead.

## Evidence to Open During the Demonstration

- `deliverables/EVALUATION_REPORT.md`: thresholds, measured blockers, scenario matrix, failure analysis.
- `deliverables/ACCESS_MATRIX.md`: who may see what, and the code that enforces each row.
- `deliverables/DECISIONS.md`: ten decisions with the evidence behind each.
- The app's **Evaluation** page (same numbers as the report).
- `data/generated/audit_log.jsonl` after the approval step.
- `tests/`: 55 tests, including "no non-HR role ever retrieves the HR record in any mode".

## Known Limitations

- Identity is a profile picker, not a login.
- The model provider (OpenRouter, free tier) receives the permitted snippets of each question. Free models may keep prompts, so only the fictional company data is ever sent.
- Free-tier rate limits: under load an answer can fail with a controlled message plus the evidence.
- 19 evaluation questions; good evidence for the design, not proof for every question.
- Creating an issue is simulated (local outbox), there is no write access to GitHub.
- The Docker image is written but was not built on the development machine (Docker not installed there).

## What Real Deployment Would Still Require

- Single sign-on with identity passed through to every tool, and per-user (not only per-role) permissions.
- A data-processing agreement with the model provider, or a self-hosted model.
- A Qdrant server instead of one in-memory index per process, once the data grows past tens of thousands of chunks.
- A real GitHub App with a narrowly scoped write permission for the approved action.
- A pilot with real engineers: feedback rate, citation-open rate, and a larger evaluation set built from their real questions.
- Monitoring of cost, latency and refusals; encryption and locking for the generated files.
