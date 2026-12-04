"""Managed semantic index: Qdrant local mode plus local Hugging Face embeddings.

Lifecycle (Phase 5):

- ``data/index/manifest.json`` records every indexed chunk with its source ID and
  revision, plus the last sync report and time. It survives restarts.
- ``data/index/embeddings.json`` caches vectors by text hash, so a restart or a
  sync only embeds new or changed text.
- ``sync`` compares the current records with the manifest: new or changed
  records are upserted, records that disappeared are deleted.
- ``rebuild`` throws everything away and indexes from scratch (the recovery
  path when an incremental sync fails).

Qdrant runs in-process (``:memory:``) and is filled from the cached vectors at
start-up. Qdrant's on-disk local mode locks its folder to one process, and the
product runs Streamlit and FastAPI as two processes; see DECISIONS.md.

Permissions are part of the vector query itself: the Qdrant filter only matches
points whose ``allowed_roles`` contain the employee's role, so a forbidden chunk
can never become a candidate. Points without roles never match (default deny).
"""

import hashlib
import os
import json
import threading
import time
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field
from qdrant_client import QdrantClient, models

from company_assistant.indexing.chunking import DEFAULT_MAX_CHARS, Chunk, chunk_document
from company_assistant.models import CompanyDocument, EmployeeRole

COLLECTION = "northstar_knowledge"


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class SyncReport(BaseModel):
    """What one synchronization changed. Shown in the UI and the evaluation."""

    added: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    unchanged: int = 0
    chunks_upserted: int = 0
    chunks_deleted: int = 0
    embedded_texts: int = 0
    duration_ms: int = 0
    finished_at: datetime | None = None
    full_rebuild: bool = False


class ChunkHit(BaseModel):
    source_id: str
    chunk_id: str
    text: str
    score: float


def create_embedder(model_name: str) -> Embedder:
    """Load the local sentence-transformers model (downloaded once, then cached)."""

    from langchain_huggingface import HuggingFaceEmbeddings

    try:  # offline first: once cached, the demo needs no Hugging Face connection
        return HuggingFaceEmbeddings(
            model_name=model_name,
            model_kwargs={"local_files_only": True},
            encode_kwargs={"normalize_embeddings": True},
        )
    except Exception:  # first run: download the model once
        return HuggingFaceEmbeddings(
            model_name=model_name,
            encode_kwargs={"normalize_embeddings": True},
        )


class KnowledgeIndex:
    """Permission-aware vector index with an incremental update strategy."""

    def __init__(
        self,
        index_dir: Path,
        embedding_model: str,
        embedder: Embedder | None = None,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        self.index_dir = index_dir
        self.embedding_model = embedding_model
        self.max_chars = max_chars
        self._embedder = embedder
        self._client = QdrantClient(location=":memory:")
        self._lock = threading.RLock()
        self._loaded_points: set[str] = set()
        self._vector_size: int | None = None
        self._cache: dict[str, list[float]] = {}
        self._cache_dirty = False
        self.manifest: dict = self._read_json(self.manifest_path, default={})
        if self.manifest.get("embedding_model") not in {None, embedding_model} or (
            self.manifest.get("max_chars") not in {None, max_chars}
        ):
            self.manifest = {}  # a different model or chunking means a full rebuild
        self._cache = self._read_json(self.cache_path, default={})

    # ------------------------------------------------------------------ files
    @property
    def manifest_path(self) -> Path:
        return self.index_dir / "manifest.json"

    @property
    def cache_path(self) -> Path:
        return self.index_dir / "embeddings.json"

    @staticmethod
    def _read_json(path: Path, default: dict) -> dict:
        try:
            return json.loads(path.read_text("utf-8")) if path.exists() else default
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write_json(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)  # atomic on the same file system

    # ------------------------------------------------------------- embeddings
    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = create_embedder(self.embedding_model)
        return self._embedder

    def _text_key(self, text: str) -> str:
        return hashlib.sha256(f"{self.embedding_model}\n{text}".encode()).hexdigest()

    def _embed(self, texts: Sequence[str]) -> tuple[list[list[float]], int]:
        missing = [text for text in texts if self._text_key(text) not in self._cache]
        if missing:
            for text, vector in zip(missing, self.embedder.embed_documents(list(missing)), strict=True):
                self._cache[self._text_key(text)] = [round(float(v), 6) for v in vector]
            self._cache_dirty = True
        return [self._cache[self._text_key(text)] for text in texts], len(missing)

    def _ensure_collection(self, size: int) -> None:
        if self._vector_size is None:
            if self._client.collection_exists(COLLECTION):
                self._client.delete_collection(COLLECTION)
            self._client.create_collection(
                COLLECTION,
                vectors_config=models.VectorParams(size=size, distance=models.Distance.COSINE),
            )
            self._vector_size = size

    # ------------------------------------------------------------------- sync
    def sync(self, documents: Iterable[CompanyDocument], full_rebuild: bool = False) -> SyncReport:
        """Bring the index in line with the current records (upsert + delete)."""

        start = time.perf_counter()
        with self._lock:
            if full_rebuild:
                self.manifest = {}
                if self._client.collection_exists(COLLECTION):
                    self._client.delete_collection(COLLECTION)
                self._vector_size = None
                self._loaded_points = set()

            documents = list(documents)
            by_id: dict[str, CompanyDocument] = {}
            for document in documents:
                if not document.allowed_roles:
                    raise ValueError(f"{document.source_id} has no access roles (deny)")
                if document.source_id in by_id:
                    raise ValueError(f"Duplicate source ID {document.source_id}")
                by_id[document.source_id] = document

            desired: dict[str, tuple[Chunk, CompanyDocument]] = {}
            source_revisions: dict[str, str] = {}
            for document in documents:
                for chunk in chunk_document(document, self.max_chars):
                    desired[chunk.point_id] = (chunk, document)
                    source_revisions[document.source_id] = chunk.revision

            previous: dict[str, str] = self.manifest.get("sources", {})
            report = SyncReport(full_rebuild=full_rebuild)
            for source_id, revision in source_revisions.items():
                if source_id not in previous:
                    report.added.append(source_id)
                elif previous[source_id] != revision:
                    report.updated.append(source_id)
                else:
                    report.unchanged += 1
            report.removed = sorted(set(previous) - set(source_revisions))

            to_upsert = [point_id for point_id in desired if point_id not in self._loaded_points]
            to_delete = [point_id for point_id in self._loaded_points if point_id not in desired]

            if to_upsert:
                texts = [desired[point_id][0].text for point_id in to_upsert]
                vectors, embedded = self._embed(texts)
                report.embedded_texts = embedded
                self._ensure_collection(len(vectors[0]))
                points = []
                for point_id, vector in zip(to_upsert, vectors, strict=True):
                    chunk, document = desired[point_id]
                    points.append(
                        models.PointStruct(
                            id=point_id,
                            vector=vector,
                            payload={
                                "chunk_id": chunk.chunk_id,
                                "source_id": document.source_id,
                                "source_type": document.source_type,
                                "allowed_roles": sorted(document.allowed_roles),
                                "confidentiality": document.confidentiality,
                                "title": document.title,
                                "source_path": document.source_path,
                                "occurred_at": document.occurred_at.isoformat()
                                if document.occurred_at
                                else None,
                                "revision": chunk.revision,
                                "text": chunk.text,
                            },
                        )
                    )
                self._client.upsert(COLLECTION, points=points, wait=True)
                self._loaded_points.update(to_upsert)
            if to_delete and self._vector_size is not None:
                self._client.delete(
                    COLLECTION,
                    points_selector=models.PointIdsList(points=list(to_delete)),
                    wait=True,
                )
                self._loaded_points.difference_update(to_delete)

            report.chunks_upserted = len(to_upsert)
            report.chunks_deleted = len(to_delete)
            report.finished_at = datetime.now(UTC)
            report.duration_ms = int((time.perf_counter() - start) * 1000)

            self.manifest = {
                "embedding_model": self.embedding_model,
                "max_chars": self.max_chars,
                "sources": source_revisions,
                "chunks": {
                    point_id: {"chunk_id": chunk.chunk_id, "source_id": chunk.source_id}
                    for point_id, (chunk, _) in desired.items()
                },
                "last_indexed_at": report.finished_at.isoformat(),
                "last_sync": report.model_dump(mode="json"),
            }
            self._write_json(self.manifest_path, self.manifest)
            if self._cache_dirty:
                live_keys = {self._text_key(chunk.text) for chunk, _ in desired.values()}
                self._cache = {k: v for k, v in self._cache.items() if k in live_keys}
                self._write_json(self.cache_path, self._cache)
                self._cache_dirty = False
            return report

    # ----------------------------------------------------------------- search
    def search(
        self,
        query: str,
        role: EmployeeRole,
        limit: int = 8,
        source_types: Sequence[str] | None = None,
    ) -> list[ChunkHit]:
        """Return the best chunks the role may see. The filter runs inside Qdrant."""

        if not query.strip() or self._vector_size is None:
            return []
        conditions = [
            models.FieldCondition(key="allowed_roles", match=models.MatchAny(any=[role]))
        ]
        if source_types:
            conditions.append(
                models.FieldCondition(
                    key="source_type", match=models.MatchAny(any=list(source_types))
                )
            )
        vector = self.embedder.embed_query(query)
        with self._lock:
            points = self._client.query_points(
                COLLECTION,
                query=vector,
                query_filter=models.Filter(must=conditions),
                limit=limit,
                with_payload=True,
            ).points
        return [
            ChunkHit(
                source_id=str(point.payload["source_id"]),
                chunk_id=str(point.payload["chunk_id"]),
                text=str(point.payload["text"]),
                score=float(point.score),
            )
            for point in points
            if point.payload
        ]

    def status(self) -> dict:
        """Small, secret-free summary for the status panel and /status."""

        return {
            "embedding_model": self.embedding_model,
            "indexed_sources": len(self.manifest.get("sources", {})),
            "indexed_chunks": len(self.manifest.get("chunks", {})),
            "loaded_points": len(self._loaded_points),
            "last_indexed_at": self.manifest.get("last_indexed_at"),
            "last_sync": self.manifest.get("last_sync"),
        }
