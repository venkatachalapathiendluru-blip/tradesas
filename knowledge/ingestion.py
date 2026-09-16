from typing import List, Dict, Any
from .models import KnowledgeDocument, KnowledgeChunk
from .chunking import chunk_by_paragraph, chunk_by_heading_then_paragraph
import re


def normalize_text(text: str) -> str:
    """
    Normalize text: replace multiple whitespace with single space, strip.
    """
    # Replace newline with space? We want to keep paragraph structure.
    # Instead, we'll just strip leading/trailing whitespace and ensure
    # multiple spaces are collapsed.
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def ingest_document(
    title: str,
    source: str,
    content: str,
    source_type: str = "",
    version: str = "",
    section: str = "",
    metadata: Dict[str, Any] = None,
    approval_status: str = "pending",
    chunking_strategy: str = "paragraph"
) -> KnowledgeDocument:
    """
    Ingest a document: normalize, chunk, and save to database.
    Returns the created KnowledgeDocument.
    """
    if metadata is None:
        metadata = {}

    # Normalize content
    normalized_content = normalize_text(content)

    # Create document
    doc = KnowledgeDocument.objects.create(
        title=title,
        source=source,
        source_type=source_type,
        version=version,
        section=section,
        content=normalized_content,
        metadata=metadata,
        approval_status=approval_status
    )

    # Chunk the content
    if chunking_strategy == "heading_paragraph":
        chunk_data_list = chunk_by_heading_then_paragraph(normalized_content)
        for i, chunk_data in enumerate(chunk_data_list):
            chunk_content = chunk_data['content']
            chunk_section = chunk_data['heading'] or section
            KnowledgeChunk.objects.create(
                document=doc,
                chunk_id=f"{doc.id}-{i}",
                content=chunk_content,
                section=chunk_section,
                metadata={}
            )
    else:  # default to paragraph
        chunks = chunk_by_paragraph(normalized_content)
        for i, chunk_content in enumerate(chunks):
            KnowledgeChunk.objects.create(
                document=doc,
                chunk_id=f"{doc.id}-{i}",
                content=chunk_content,
                section=section,
                metadata={}
            )

    return doc


def ingest_document_from_dict(doc_dict: Dict[str, Any]) -> KnowledgeDocument:
    """
    Ingest a document from a dictionary (useful for structured data).
    Expected keys: title, source, content, source_type, version, section, metadata, approval_status, chunking_strategy
    """
    return ingest_document(**doc_dict)
