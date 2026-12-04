"""Chunking and the managed semantic index."""

from company_assistant.indexing.chunking import Chunk, chunk_document, document_revision
from company_assistant.indexing.index import ChunkHit, KnowledgeIndex, SyncReport

__all__ = [
    "Chunk",
    "ChunkHit",
    "KnowledgeIndex",
    "SyncReport",
    "chunk_document",
    "document_revision",
]
