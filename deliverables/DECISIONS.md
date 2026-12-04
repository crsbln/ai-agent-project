# Decision Log

Meaningful product and architecture decisions. Solo project: every decision is owned by Chris (AI PM). The coding agent (Claude Code) proposed and implemented; I reviewed the evidence listed.

### Decision 1: Release coordination for Engineering as the product

- **Phase:** 1 (frame the product)
- **Context:** Four profiles, one fictional company. Most risk cases (injection, approval, live GitHub, follow-up context) sit in the engineering workflow; the Acme date conflict shows the cost of not reconciling sources.
- **Options considered:** Customer Success desk (refunds, cases); Finance reporting; Engineering release coordination.
- **Coding-agent contribution:** summarised every fixture, its roles and the contradictions (5 Sep vs 18 Sep, archived vs current refund policy, injection in SLACK-ATLAS-103).
- **Evidence reviewed:** `data/raw/*`, `data/evaluation/cases.json` (6 of 12 cases are Leo's).
- **Decision and owner:** Leo Martins (Engineering), Atlas release coordination. Other profiles stay available as permission contrasts. Owner: Chris.
- **Consequences or follow-up:** live GitHub and the action fit naturally; refund questions are out of scope for the primary user.
- **Status:** Accepted

### Decision 2: Permissions enforced before retrieval, in code, three times

- **Phase:** 2 (information boundary)
- **Context:** A system prompt cannot guarantee that the model won't reveal what it has seen.
- **Options considered:** (a) tell the model the role in the prompt; (b) filter results after search; (c) filter before ranking and never give the model forbidden text.
- **Coding-agent contribution:** implemented (c) as `filter_permitted` (lexical), Qdrant payload filter (semantic), role sets in the database tools, plus a re-check on output and on every citation.
- **Evidence reviewed:** permission tests across 3 roles × 3 modes × 4 adversarial questions; evaluation: 0 forbidden sources in any top-20 result.
- **Decision and owner:** (c), default deny. Rejected (a) because a prompt is only an instruction; (b) because the forbidden text would already have been loaded and could reach logs or traces. Owner: Chris.
- **Consequences or follow-up:** the agent can't say "a document exists but you may not see it". It says it found no permitted evidence. That's intentional (no probing).
- **Status:** Accepted

### Decision 3: Hybrid retrieval (RRF) as the default, chosen by measurement

- **Phase:** 5 (managed RAG)
- **Context:** The course asks to compare lexical, semantic and hybrid on shared questions before choosing.
- **Options considered:** lexical (starter), semantic (Qdrant + `all-MiniLM-L6-v2`), hybrid (Reciprocal Rank Fusion, k = 60).
- **Coding-agent contribution:** built the three modes behind one `search()` function and the comparison in `evaluation/runner.py`.
- **Evidence reviewed:** retrieval alone, 11 cases with document evidence, top 5: hybrid mean recall **0.92** (9/11 complete) vs lexical 0.85 (7/11) and semantic 0.83 (7/11); 0 forbidden sources in every mode; median latency 8 ms hybrid, 1 ms lexical, 29 ms semantic (all far below the 50 ms budget).
- **Decision and owner:** hybrid by default; the other two stay selectable for comparison. RRF instead of weighted scores because lexical coverage and cosine similarity are on different scales. Owner: Chris.
- **Consequences or follow-up:** semantic search never returns "nothing" (the revenue question still scores 0.57 on Atlas emails), so abstention has to come from the agent and the validator, not from retrieval.
- **Status:** Accepted

### Decision 4: Qdrant in-memory per process, persisted through a manifest and an embedding cache

- **Phase:** 5 (index lifecycle)
- **Context:** Streamlit and FastAPI run as two processes and both need the index.
- **Options considered:** (a) Qdrant on-disk local mode (`path=`); (b) a Qdrant server container; (c) Qdrant `:memory:` in each process, filled from `data/index/manifest.json` + `embeddings.json`.
- **Coding-agent contribution:** tested (a): a second process opening the same folder is refused ("Storage folder … is already accessed by another instance of Qdrant client"). Implemented (c).
- **Evidence reviewed:** the lock test above; restart test: a new process re-indexes 15 records with **0** new embeddings (cache hit); lifecycle test: add → found, change → 1 chunk replaced, delete → gone.
- **Decision and owner:** (c). (b) is the production answer but adds a server the core project forbids. Owner: Chris.
- **Consequences or follow-up:** start-up cost is one cache read; at 50k+ chunks a Qdrant server becomes necessary.
- **Status:** Accepted

### Decision 5: Keep one chunk per record (800-character limit)

- **Phase:** 5
- **Context:** Compare at least two chunking choices and keep the simplest one the evidence supports.
- **Options considered:** 800-character paragraph packing (≈ one chunk per record) vs 300-character chunks.
- **Evidence reviewed:** 55 vs 59 chunks; semantic recall 0.83 vs 0.88; **hybrid recall 0.92 for both**.
- **Decision and owner:** 800. The default mode doesn't benefit from smaller chunks, and one chunk per record keeps citations 1:1. Owner: Chris.
- **Status:** Accepted

### Decision 6: Live source = `qdrant/qdrant-client` issues, read-only, Engineering only, with local fallback

- **Phase:** 4 (live GitHub)
- **Context:** Must be safe for everyone, useful for the workflow, and not require personal credentials.
- **Options considered:** a new repo with copied Atlas issues (would mean publishing fake company data); a random popular repo; the vector-store library the assistant itself depends on.
- **Coding-agent contribution:** `connectors/github_live.py` with `httpx` (no SDK): only `GET /issues`, PRs dropped, pagination via `Link` header (≤ 3 pages), 15-minute cache, explicit fallback on HTTP/rate-limit/network errors.
- **Evidence reviewed:** live fetch of 40 open issues; mocked tests for pagination, 404, rate limit, network error, invalid repo, token never in output.
- **Decision and owner:** `qdrant/qdrant-client` as an engineering *dependency watch* (its open issues are about Qdrant local mode, which this product runs on). Stable ID from repo + number. Rate-limit assumption: 60 unauthenticated requests/hour, one sync uses ≤ 3. Token optional, `.env` only. Owner: Chris.
- **Consequences or follow-up:** the local Atlas export stays loaded at all times (it is the company's own tracker); the live repo adds to it. EVAL-012 is run with a simulated outage.
- **Status:** Accepted

### Decision 7: One `create_agent` with six narrow tools, identity in runtime context

- **Phase:** 6 (tools and agent)
- **Options considered:** a fixed retrieve-then-generate chain; one tool-using agent; multiple agents (excluded by the brief).
- **Coding-agent contribution:** tools as plain typed functions (`tools/toolkit.py`, tested directly with normal/denied/empty/failure inputs), wrapped for LangChain with `ToolRuntime` so the employee is **not** a tool argument the model could change. Limits: 6 model calls, 6 tool calls, 30 s timeout, no retries.
- **Evidence reviewed:** scripted-model tests: tool trace, citation validation, a fake citation removed, injection warning, model passing `employee_id: maya` is ignored (Leo's role still applies).
- **Decision and owner:** one agent: `search_company_knowledge`, `search_work_items`, `get_support_case`, `get_project_status`, `compare_sources`, `propose_action`. Owner: Chris.
- **Why six tools, not the brief's four or five:** the brief's "support-case or project lookup" is split into two tools on purpose. They have different permissions (support cases: Customer Success and Finance only; project status: every role except People Operations, so Leo's main lookup) and different inputs (an exact `CASE-481` ID against an optional project name). One combined tool would need a "kind" argument and a mixed permission rule that the model could steer; two narrow tools keep each permission check one line and testable on its own. The other five are the brief's own list. The agent's limit stays the same: at most 6 tool calls per answer, whichever tools it picks.
- **Tool tests completed (4 December):** every tool is now called directly with normal, denied, empty and failure inputs (`tests/test_tools_actions.py`). Writing the missing failure cases showed that the two search tools and `propose_action` raised an exception when the index or the draft store failed; they now return a controlled `error` state, the trace shows it, and the answer carries a "Tool failure" warning (`test_search_index_failure_is_disclosed`), like the database lookups already did.
- **Status:** Accepted

### Decision 8: Approval by payload hash; execution simulated

- **Phase:** 6 (human approval)
- **Context:** The agent may draft; only a person may execute, and only what they saw.
- **Options considered:** LangChain human-in-the-loop interrupt; a separate proposal store with its own API.
- **Decision and owner:** a separate `ActionStore` with an explicit state machine (pending → approved → executed/failed; edit keeps it pending with a new hash; reject). Approval must carry the SHA-256 of the displayed payload and is re-checked for identity and role. Execution writes to a local outbox: no write token exists in the prototype. Every step goes to an append-only audit log. The interrupt approach was rejected because it ties approval to the agent's own run and conversation state. Owner: Chris.
- **Evidence reviewed:** approval check in the evaluation: wrong hash refused, other employee refused, edited → new hash, approved → executed, rejected, failed (non-simulated destination).
- **Status:** Accepted

### Decision 9: Model provider (Groq planned, OpenRouter measured), deterministic fallback

- **Phase:** 6–8
- **Context:** Core path is Groq; the free tier limits tokens per minute.
- **Decision and owner:** temperature 0, `reasoning_effort=low`, 1,500 output tokens, short prompt and 420-character evidence excerpts to stay under the free-tier limits. If the model is unavailable (no key, rate limit, timeout), the service returns a controlled `error` status **plus permitted evidence**, never a guess. Owner: Chris.
- **Update, 4 December 2026:** Groq answered `signup_blocked` for a new account on 3 December (with and without VPN). Mistral's free plan returned HTTP 402 (no API budget), and Google AI Studio asked for age verification. OpenRouter's free tier worked: `google/gemma-4-26b-a4b-it:free` with `openrouter/free` as the server-side backup. The agent variants were measured there. The agent, tools, prompt and cases did not change; `LLM_PROVIDER` in `.env` selects the provider. The free quota is 50 requests a day, so the evaluation runner stops at the quota and continues with `--resume`.
- **Status:** Accepted

### Decision 10: Final release decision

- **Phase:** 10
- **Context / evidence:** see `EVALUATION_REPORT.md` (variants, scenario matrix, blockers).
- **Decision and owner:** **Demonstrate with explicit limitations.** Reasoning and the remaining risks are in the evaluation report. Owner: Chris.
- **Status:** Accepted

### Decision 11: Plan B, fixed rules instead of the agent, measured

- **Phase:** 8 (evaluation), added 4 December 2026
- **Context:** The obvious challenge to an agent: "couldn't simple if-rules do this?" Until now that was a design on a slide, not a measurement.
- **Options considered:** argue it on the slide only; build the rules and run them on the same 19 questions; also test them on the same questions in other words.
- **Decision and owner:** built eight keyword rules (`src/company_assistant/rules.py`) on the same Toolkit and the same three locks, no model; a question no rule fits gets plain search. Measured on the 19 questions and on 36 rewordings written by a separate helper that saw neither the rules nor the grading. Rules and rewordings were committed (`e918344`) before that run; nothing was changed after it. Owner: Chris.
- **Evidence reviewed:** 19 questions: 16 pass, same as the hybrid agent, median 7 ms against 19 s. Rewordings: 22 of 36 pass (61 %, below the 75 % bar), 12 of 36 found no rule, and one question was routed to the "create an issue" rule because it contained "open" and "issue" (the draft waited for approval; nothing ran). 0 permission leaks, 0 unapproved actions in both runs. The agent has not been run on the rewordings yet (free daily quota).
- **Consequence:** the agent stays the product; fixed code keeps every safety-critical step (permissions, approval, citation check, step limit). A rule is the right fix where the agent is unreliable on a narrow, known request (for example: "create an issue" goes straight to a draft). Next measurement: the agent on the same 36 rewordings.
- **Status:** Accepted; its consequence is revised by Decision 12

### Decision 12: Start with workflows plus a free AI picker; the agent later runs the workflows

- **Phase:** 9 (release and next steps), added 4 December 2026
- **Context:** Decision 11 showed the rules tie the agent on the 19 questions (16 each) at 7 ms instead of 19 s, but break on other wording (12 of 36 found no rule). The agent missed its 10 s speed goal and was not consistent (the same "create an issue" question passed on 3 December and got stuck on 4 December). Small companies have no AI budget. The rules and the agent already share the same six tools and the same three locks; they differ only in who decides which tool runs.
- **Options considered:** keep the agent as the product; switch to rules only; combine them: a free model only picks which workflow fits the question (or "none, ask the user"), and fixed code runs the workflow and writes the answer.
- **Decision and owner:** combine them, for today's scope. Each recurring question becomes a workflow; the free model picks one in a single call, and when it is unsure it asks "did you mean…?" instead of guessing. As the company grows (1 to 3 years, depending on the growth rate), the workflows become the agent's tools and the evaluation questions its test set. Owner: Chris.
- **Evidence reviewed:** Decision 11's measurements; the agent's 19 s median and its two step-limit failures (EVAL-010, PROD-004) in the evaluation report. Not yet built or measured: the picker itself and its accuracy on the 36 rewordings.
- **Consequence:** a workflow's answer is the same every time; the remaining risk moves to the picker choosing the wrong workflow, which is why it needs an "unsure, ask back" path and its own measurement. Next steps: build the picker with scripted-model tests, then run it on the same 36 rewordings (about 36 model requests).
- **Status:** Accepted as direction; not built yet
