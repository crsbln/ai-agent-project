"""Test doubles: a fast deterministic embedder and a scripted chat model."""

import hashlib
import math
import re
import tempfile
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from company_assistant.config import Settings

ROOT = Path(__file__).resolve().parents[1]


class HashEmbedder:
    """Bag-of-words hashing vectors: deterministic, offline, good enough for tests."""

    dims = 128

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dims
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            if len(token) > 2:
                bucket = int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dims
                vector[bucket] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class ScriptedModel(BaseChatModel):
    """Returns pre-written AI messages in order; records what it was sent."""

    responses: list = []
    calls: int = 0
    seen_messages: list = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen_messages.append(list(messages))
        message = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    @property
    def _llm_type(self) -> str:
        return "scripted"


def tool_call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def final(text: str) -> AIMessage:
    return AIMessage(content=text, response_metadata={"finish_reason": "stop"})


def temp_settings(**overrides) -> Settings:
    tmp = Path(tempfile.mkdtemp())
    values = {
        "data_root": ROOT / "data/raw",
        "database_path": ROOT / "data/database/company.db",
        "index_dir": tmp / "index",
        "generated_dir": tmp / "generated",
        "feedback_dir": tmp / "feedback",
        "embedding_model": "test-hash-embedder",
        "default_mode": "hybrid",
        "github_repository": "",
        "github_token": "",
        "github_max_issues": 40,
        "github_cache_minutes": 15,
        "action_destination": "simulated-github://northstar-labs/atlas/issues",
    }
    values.update(overrides)
    return Settings(**values)
