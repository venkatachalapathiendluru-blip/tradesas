from typing import List, Dict, Any
from django.db import models
from .models import KnowledgeDocument, KnowledgeChunk
import re


def search_chunks(
    query: str,
    filters: Dict[str, Any] = None,
    limit: int = 10
) -> List[Dict[str, Any]]:
    """
    Search for chunks containing the query (case-insensitive).
    Returns a list of dictionaries with chunk information and relevance.
    """
    if filters is None:
        filters = {}

    # Start with all chunks
    chunks = KnowledgeChunk.objects.all()

    # Apply filters on chunk or document fields
    # We can filter by document fields via the foreign key
    if 'source' in filters:
        chunks = chunks.filter(document__source__icontains=filters['source'])
    if 'source_type' in filters:
        chunks = chunks.filter(document__source_type__iexact=filters['source_type'])
    if 'version' in filters:
        chunks = chunks.filter(document__version__iexact=filters['version'])
    if 'approval_status' in filters:
        chunks = chunks.filter(document__approval_status=filters['approval_status'])
    if 'section' in filters:
        chunks = chunks.filter(section__icontains=filters['section'])

    # Text search: case-insensitive contains
    chunks = chunks.filter(content__icontains=query)

    # Order by something relevant? We'll order by document creation (newer first) for now
    chunks = chunks.order_by('-document__created_at')[:limit]

    results = []
    for chunk in chunks:
        # Highlight the query in content (simple)
        content = chunk.content
        # Replace the query with a highlighted version (using ** for simplicity)
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        highlighted = pattern.sub(f"**{query}**", content)

        results.append({
            'chunk_id': chunk.chunk_id,
            'document_id': chunk.document.id,
            'document_title': chunk.document.title,
            'document_source': chunk.document.source,
            'document_source_type': chunk.document.source_type,
            'document_version': chunk.document.version,
            'section': chunk.section,
            'content': chunk.content,
            'highlighted_content': highlighted,
            'metadata': chunk.metadata,
            'document_metadata': chunk.document.metadata,
            'approval_status': chunk.document.approval_status,
            # We don't have a relevance score, but we can compute something like term frequency
            # For now, we'll set a placeholder
            'relevance': 1.0
        })

    return results


def search_documents(
    query: str,
    filters: Dict[str, Any] = None,
    limit: int = 10
) -> List[Dict[str, Any]]:
    """
    Search for documents containing the query in title or content.
    Returns a list of dictionaries with document information.
    """
    if filters is None:
        filters = {}

    docs = KnowledgeDocument.objects.all()

    if 'source' in filters:
        docs = docs.filter(source__icontains=filters['source'])
    if 'source_type' in filters:
        docs = docs.filter(source_type__iexact=filters['source_type'])
    if 'version' in filters:
        docs = docs.filter(version__iexact=filters['version'])
    if 'approval_status' in filters:
        docs = docs.filter(approval_status=filters['approval_status'])
    if 'section' in filters:
        docs = docs.filter(section__icontains=filters['section'])

    # Search in title and content
    docs = docs.filter(
        models.Q(title__icontains=query) | models.Q(content__icontains=query)
    ).distinct()

    docs = docs.order_by('-created_at')[:limit]

    results = []
    for doc in docs:
        results.append({
            'document_id': doc.id,
            'title': doc.title,
            'source': doc.source,
            'source_type': doc.source_type,
            'version': doc.version,
            'section': doc.section,
            'content': doc.content[:500],  # preview
            'metadata': doc.metadata,
            'approval_status': doc.approval_status,
            'created_at': doc.created_at,
            'updated_at': doc.updated_at,
        })

    return results
