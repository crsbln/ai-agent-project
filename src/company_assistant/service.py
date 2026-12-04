"""Interface-independent application service shared by Streamlit and FastAPI.

``answer_with_baseline`` is the supplied lexical starter, kept runnable as the
comparison point. ``AssistantService`` is the evaluated product: connectors,
managed index, tools, one agent, approval store and feedback store.
"""

import os
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from textwrap import shorten

from company_assistant.actions import ActionStore
from company_assistant.config import Settings, get_settings
from company_assistant.connectors import load_all_documents
from company_assistant.connectors.github_live import LiveGitHubResult, load_live_issues_cached
from company_assistant.feedback import FeedbackStore
from company_assistant.indexing import KnowledgeIndex, SyncReport
from company_assistant.models import (
    Answer,
    Citation,
    CompanyDocument,
    EmployeeContext,
    RetrievalMode,
)
from company_assistant.retrieval import lexical_search, search
from company_assistant.tools import Toolkit

EMPLOYEES = {
    "maya": EmployeeContext(employee_id="maya", display_name="Maya Chen", role="customer_success"),
    "leo": EmployeeContext(employee_id="leo", display_name="Leo Martins", role="engineering"),
    "priya": EmployeeContext(
        employee_id="priya", display_name="Priya Shah", role="people_operations"
    ),
    "omar": EmployeeContext(employee_id="omar", display_name="Omar Haddad", role="finance"),
}

PROVIDER_ENV = {
    "groq": ("GROQ_API_KEY", "GROQ_MODEL", "openai/gpt-oss-20b"),
    "mistral": ("MISTRAL_API_KEY", "MISTRAL_MODEL", "ministral-14b-latest"),
    "openrouter": ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free"),
    "google": ("GOOGLE_API_KEY", "GOOGLE_MODEL", "gemma-4-26b-a4b-it"),
}


def _excerpt(content: str, width: int = 240) -> str:
    """Create a compact readable preview without cutting a word in half."""

    normalized = " ".join(content.split())
    return shorten(normalized, width=width, placeholder="...")


def _citation(document: CompanyDocument) -> Citation:
    return Citation(
        source_id=document.source_id,
        title=document.title,
        source_type=document.source_type,
        source_path=document.source_path,
        occurred_at=document.occurred_at,
        url=str(document.metadata.get("url")) if document.metadata.get("url") else None,
    )


def answer_with_baseline(
    question: str,
    employee: EmployeeContext,
    data_root: Path = Path("data/raw"),
) -> Answer:
    """Return extractive evidence from the deterministic starter retriever.

    Kept unchanged as the comparison point for the evaluated product.
    """

    documents = load_all_documents(data_root)
    results = lexical_search(question, documents, employee)
    if not results:
        return Answer(
            status="insufficient_evidence",
            text="I could not find permitted evidence for this question.",
            trace=["Loaded local exports", "Applied role filter", "Ran lexical search"],
        )

    evidence_lines = [
        f"- {result.document.title}: {_excerpt(result.document.content)}"
        for result in results
    ]
    return Answer(
        status="evidence_found",
        text="Baseline evidence found:\n" + "\n".join(evidence_lines),
        citations=[_citation(result.document) for result in results],
        trace=[
            "Loaded local exports",
            f"Applied role filter for {employee.role}",
            f"Returned {len(results)} lexical results",
            "No language model or agent was used",
        ],
    )


def model_status() -> dict:
    """Which model is configured, without revealing or using the key."""

    provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    key_env, model_env, default = PROVIDER_ENV.get(provider, ("", "", ""))
    return {
        "provider": provider,
        "model": os.getenv(model_env, default) if model_env else None,
        "configured": bool(key_env and os.getenv(key_env, "").strip()),
    }


def _friendly_error(error: Exception) -> str:
    name = type(error).__name__
    if "RateLimit" in name or "429" in str(error):
        return "the model provider's rate limit was reached; wait a minute and retry"
    if "Timeout" in name:
        return "the model provider did not answer within 30 seconds"
    if "Authentication" in name or "401" in str(error):
        return "the model API key was rejected"
    if isinstance(error, ValueError) and "API_KEY" in str(error):
        return str(error)
    return f"model call failed ({name})"


class AssistantService:
    """Owns the loaded sources, index and stores for one process."""

    def __init__(self, settings: Settings | None = None, embedder=None, model=None) -> None:
        self.settings = settings or get_settings()
        self._lock = threading.RLock()
        self._model = model
        self.index = KnowledgeIndex(
            self.settings.index_dir, self.settings.embedding_model, embedder=embedder
        )
        self.actions = ActionStore(self.settings.generated_dir, self.settings.action_destination)
        self.feedback = FeedbackStore(self.settings.feedback_dir)
        self.live_github = LiveGitHubResult(status="disabled")
        self.documents_by_id: dict[str, CompanyDocument] = {}
        self.last_sync: SyncReport | None = None
        self.refresh_sources()
        if embedder is None:
            self.index.embedder.embed_query("warm-up")  # load the model now, not on question one

    # ---------------------------------------------------------------- sources
    def refresh_sources(self, force_live: bool = False, full_rebuild: bool = False) -> SyncReport:
        """Reload every connector and synchronise the index (upsert + delete)."""

        with self._lock:
            documents = load_all_documents(self.settings.data_root)
            self.live_github = load_live_issues_cached(
                self.settings.github_repository,
                self.settings.github_token,
                self.settings.generated_dir / "github_live_cache.json",
                cache_minutes=self.settings.github_cache_minutes,
                max_issues=self.settings.github_max_issues,
                force=force_live,
            )
            documents.extend(self.live_github.documents)
            self.documents_by_id = {doc.source_id: doc for doc in documents}
            self.last_sync = self.index.sync(documents, full_rebuild=full_rebuild)
            return self.last_sync

    @property
    def toolkit(self) -> Toolkit:
        return Toolkit(
            documents_by_id=self.documents_by_id,
            index=self.index,
            database_path=self.settings.database_path,
            actions=self.actions,
            live_github=self.live_github,
        )

    def open_source(self, source_id: str, employee: EmployeeContext) -> CompanyDocument | None:
        return self.toolkit.open_source(employee, source_id)

    # ------------------------------------------------------------------ model
    def get_model(self):
        if self._model is None:
            from company_assistant.llm import create_chat_model

            model = create_chat_model(max_tokens=1500)
            if model_status()["provider"] == "groq" and hasattr(model, "reasoning_effort"):
                model.reasoning_effort = os.getenv("GROQ_REASONING_EFFORT", "low")
            self._model = model
        return self._model

    # ----------------------------------------------------------------- answer
    def evidence_answer(
        self, question: str, employee: EmployeeContext, mode: RetrievalMode, note: str = ""
    ) -> Answer:
        """Retrieval-only answer (no model): the lexical baseline generalised to all modes."""

        start = time.perf_counter()
        results = search(question, mode, self.index, self.documents_by_id, employee, limit=4)
        trace = [
            f"Identity: {employee.display_name} ({employee.role}); role filter applied before retrieval",
            f"Ran {mode} retrieval over permitted records",
            "No language model or agent was used",
        ]
        if not results:
            return Answer(
                status="insufficient_evidence",
                text=(note + "\n\n" if note else "")
                + "I could not find permitted evidence for this question.",
                retrieval_mode=mode,
                trace=trace,
                answer_id=uuid.uuid4().hex[:12],
                latency_ms=int((time.perf_counter() - start) * 1000),
            )
        lines = [
            f"- **{r.document.source_id}** {r.document.title}: "
            f"{_excerpt(r.snippet or r.document.content)}"
            for r in results
        ]
        return Answer(
            status="evidence_found",
            text=(note + "\n\n" if note else "") + "Evidence found (not a synthesized answer):\n"
            + "\n".join(lines),
            retrieval_mode=mode,
            citations=[_citation(r.document) for r in results],
            trace=trace,
            answer_id=uuid.uuid4().hex[:12],
            latency_ms=int((time.perf_counter() - start) * 1000),
        )

    def ask(
        self,
        question: str,
        employee: EmployeeContext,
        mode: RetrievalMode | None = None,
        history: Sequence[dict[str, str]] | None = None,
        use_agent: bool = True,
    ) -> Answer:
        mode = mode or self.settings.default_mode  # type: ignore[assignment]
        if not use_agent:
            return self.evidence_answer(question, employee, mode)
        from company_assistant.agent import run_agent

        status = model_status()
        try:
            model = self.get_model()
            return run_agent(
                question,
                employee,
                mode,
                self.toolkit,
                model,
                history=history,
                model_name=f"{status['provider']}:{status['model']}",
            )
        except Exception as error:  # controlled state instead of a crash
            answer = self.evidence_answer(
                question,
                employee,
                mode,
                note=f"**The agent is unavailable: {_friendly_error(error)}.** "
                "Showing permitted evidence only.",
            )
            answer.status = "error"
            answer.warnings.append(f"Agent unavailable: {_friendly_error(error)}")
            return answer

    # ----------------------------------------------------------------- status
    def status(self) -> dict:
        counts: dict[str, int] = {}
        for document in self.documents_by_id.values():
            key = "github (live)" if document.metadata.get("live") else document.source_type
            counts[key] = counts.get(key, 0) + 1
        return {
            "model": model_status(),
            "index": self.index.status(),
            "github_live": {
                "status": self.live_github.status,
                "label": self.live_github.label,
                "repository": self.live_github.repository,
                "fetched_at": self.live_github.fetched_at.isoformat()
                if self.live_github.fetched_at
                else None,
                "issues": len(self.live_github.documents),
                "error": self.live_github.error,
            },
            "sources": counts,
            "default_mode": self.settings.default_mode,
        }


_service: AssistantService | None = None
_service_lock = threading.Lock()


def get_service() -> AssistantService:
    """Process-wide singleton (FastAPI); Streamlit wraps it in cache_resource."""

    global _service
    with _service_lock:
        if _service is None:
            _service = AssistantService()
        return _service
