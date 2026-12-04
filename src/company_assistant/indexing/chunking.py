"""Source-aware chunking with stable, revision-based chunk IDs.

Messages, emails and issues are short, so each record becomes one chunk.
Documents are split on paragraphs and packed up to ``max_chars``. The chunk ID
is derived from the source ID, a hash of the record's content and metadata
(its revision) and the chunk position. When a record changes, its revision
changes, so old chunks are deleted and new ones are inserted; when nothing
changed, the IDs are identical and the index is left alone.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass

from company_assistant.models import CompanyDocument

CHUNK_NAMESPACE = uuid.UUID("6f1b8a52-2f5e-4c43-9a55-6f2b7e5d0a11")
DEFAULT_MAX_CHARS = 800


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    point_id: str
    source_id: str
    revision: str
    position: int
    text: str


def document_revision(document: CompanyDocument) -> str:
    """Hash everything that should trigger re-indexing when it changes."""

    material = json.dumps(
        {
            "title": document.title,
            "content": document.content,
            "roles": sorted(document.allowed_roles),
            "confidentiality": document.confidentiality,
            "occurred_at": document.occurred_at.isoformat() if document.occurred_at else None,
            "metadata": document.metadata,
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def _split(text: str, max_chars: int) -> list[str]:
    paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        while len(paragraph) > max_chars:  # very long paragraph: hard split
            chunks.append(paragraph[:max_chars])
            paragraph = paragraph[max_chars:]
        if current and len(current) + len(paragraph) + 2 > max_chars:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks or [text[:max_chars]]


def chunk_document(document: CompanyDocument, max_chars: int = DEFAULT_MAX_CHARS) -> list[Chunk]:
    """Return the chunks for one record, each prefixed with its title."""

    revision = document_revision(document)
    if document.source_type == "document":
        parts = _split(document.content, max_chars)
    else:
        parts = [document.content]
    chunks = []
    for position, part in enumerate(parts):
        chunk_id = f"{document.source_id}::{revision}::{position}"
        chunks.append(
            Chunk(
                chunk_id=chunk_id,
                point_id=str(uuid.uuid5(CHUNK_NAMESPACE, chunk_id)),
                source_id=document.source_id,
                revision=revision,
                position=position,
                text=f"{document.title}\n{part}",
            )
        )
    return chunks
