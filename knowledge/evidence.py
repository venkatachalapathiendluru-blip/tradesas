from typing import List, Dict, Any
from datetime import datetime


class EvidencePackage:
    """
    Represents a package of evidence retrieved from the knowledge base.
    """
    def __init__(
        self,
        query: str,
        results: List[Dict[str, Any]],
        retrieval_metadata: Dict[str, Any] = None
    ):
        self.query = query
        self.results = results
        self.retrieval_metadata = retrieval_metadata or {}
        self.timestamp = datetime.utcnow()

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert the evidence package to a dictionary for serialization.
        """
        return {
            'query': self.query,
            'results': self.results,
            'retrieval_metadata': self.retrieval_metadata,
            'timestamp': self.timestamp.isoformat() + 'Z'
        }

    def get_citations(self) -> List[Dict[str, Any]]:
        """
        Extract citation information from results.
        """
        citations = []
        for result in self.results:
            citation = {
                'document_id': result.get('document_id'),
                'document_title': result.get('document_title'),
                'source': result.get('document_source'),
                'source_type': result.get('document_source_type'),
                'version': result.get('document_version'),
                'section': result.get('section'),
                'chunk_id': result.get('chunk_id'),
                'highlighted_content': result.get('highlighted_content'),
            }
            citations.append(citation)
        return citations

    def get_unique_sources(self) -> List[str]:
        """
        Get a list of unique sources cited in the evidence.
        """
        sources = set()
        for result in self.results:
            source = result.get('document_source')
            if source:
                sources.add(source)
        return list(sources)
