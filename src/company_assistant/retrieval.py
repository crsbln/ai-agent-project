"""Three retrieval modes over the same permitted records.

- ``lexical``: the supplied deterministic baseline (kept unchanged for comparison).
- ``semantic``: Qdrant vector search with local Hugging Face embeddings.
- ``hybrid``: Reciprocal Rank Fusion (RRF) of the lexical and semantic rankings.

Every mode applies the employee's role before ranking: lexical through
``filter_permitted`` and semantic through the Qdrant payload filter. Results are
re-checked with ``is_permitted`` before they leave this module (defence in depth).
"""

import re
from collections.abc import Iterable, Sequence

from company_assistant.indexing import KnowledgeIndex
from company_assistant.models import (
    CompanyDocument,
    EmployeeContext,
    RetrievalMode,
    SearchResult,
)
from company_assistant.security import filter_permitted, is_permitted

TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9]+")
RRF_K = 60  # standard constant; dampens the influence of rank position
SEMANTIC_MIN_SCORE = 0.2  # cosine similarity below this is treated as noise


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_PATTERN.findall(text) if len(token) > 2}


def lexical_search(
    query: str,
    documents: Iterable[CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
) -> list[SearchResult]:
    """Rank permitted documents by query-token coverage.

    This transparent baseline is intentionally limited. Preserve it when adding
    semantic retrieval so the project can measure whether complexity helps.
    """

    query_tokens = _tokens(query)
    if not query_tokens:
        return []

    results: list[SearchResult] = []
    for document in filter_permitted(documents, employee):
        document_tokens = _tokens(f"{document.title} {document.content}")
        score = len(query_tokens.intersection(document_tokens)) / len(query_tokens)
        if score > 0:
            results.append(SearchResult(document=document, score=score))

    results.sort(
        key=lambda result: (
            result.score,
            result.document.occurred_at.timestamp()
            if result.document.occurred_at
            else 0.0,
        ),
        reverse=True,
    )
    return results[:limit]


def semantic_search(
    query: str,
    index: KnowledgeIndex,
    documents_by_id: dict[str, CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
    source_types: Sequence[str] | None = None,
    min_score: float = SEMANTIC_MIN_SCORE,
) -> list[SearchResult]:
    """Vector search; chunks are grouped so each source appears once."""

    hits = index.search(query, employee.role, limit=limit * 3, source_types=source_types)
    best: dict[str, SearchResult] = {}
    for hit in hits:
        document = documents_by_id.get(hit.source_id)
        # A chunk whose source vanished or whose roles changed is dropped here.
        if document is None or not is_permitted(document, employee) or hit.score < min_score:
            continue
        if hit.source_id not in best or hit.score > best[hit.source_id].score:
            prefix = f"{document.title}\n"
            snippet = hit.text[len(prefix):] if hit.text.startswith(prefix) else hit.text
            best[hit.source_id] = SearchResult(
                document=document, score=hit.score, snippet=snippet, chunk_id=hit.chunk_id
            )
    ranked = sorted(best.values(), key=lambda result: result.score, reverse=True)
    return ranked[:limit]


def hybrid_search(
    query: str,
    index: KnowledgeIndex,
    documents_by_id: dict[str, CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
    source_types: Sequence[str] | None = None,
) -> list[SearchResult]:
    """Fuse both rankings with RRF: score = sum of 1 / (60 + rank).

    RRF needs no score normalisation (lexical coverage and cosine similarity
    live on different scales) and rewards sources that both methods rank high.
    """

    pool = [
        document
        for document in documents_by_id.values()
        if not source_types or document.source_type in source_types
    ]
    lexical = lexical_search(query, pool, employee, limit=limit * 3)
    semantic = semantic_search(
        query, index, documents_by_id, employee, limit=limit * 3, source_types=source_types
    )
    fused: dict[str, float] = {}
    snippets: dict[str, SearchResult] = {}
    for ranking in (lexical, semantic):
        for rank, result in enumerate(ranking, start=1):
            source_id = result.document.source_id
            fused[source_id] = fused.get(source_id, 0.0) + 1.0 / (RRF_K + rank)
            if result.snippet or source_id not in snippets:
                snippets[source_id] = result
    ranked = sorted(fused.items(), key=lambda item: item[1], reverse=True)[:limit]
    return [
        SearchResult(
            document=snippets[source_id].document,
            score=round(score, 5),
            snippet=snippets[source_id].snippet,
            chunk_id=snippets[source_id].chunk_id,
        )
        for source_id, score in ranked
    ]


def search(
    query: str,
    mode: RetrievalMode,
    index: KnowledgeIndex,
    documents_by_id: dict[str, CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
    source_types: Sequence[str] | None = None,
) -> list[SearchResult]:
    """Single entry point used by tools, the service and the evaluation."""

    if mode == "lexical":
        pool = [
            document
            for document in documents_by_id.values()
            if not source_types or document.source_type in source_types
        ]
        results = lexical_search(query, pool, employee, limit=limit)
    elif mode == "semantic":
        results = semantic_search(
            query, index, documents_by_id, employee, limit=limit, source_types=source_types
        )
    else:
        results = hybrid_search(
            query, index, documents_by_id, employee, limit=limit, source_types=source_types
        )
    # Defence in depth: nothing unpermitted leaves the retrieval layer.
    return [result for result in results if is_permitted(result.document, employee)]
