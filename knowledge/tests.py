from django.test import TestCase
from .models import KnowledgeDocument, KnowledgeChunk
from .ingestion import ingest_document
from .retrieval import search_chunks, search_documents


class KnowledgeRagTest(TestCase):
    def test_document_ingestion(self):
        doc = ingest_document(
            title="Test Document",
            source="Test Source",
            content="This is a test document. It has two sentences.",
            source_type="test",
            version="1.0",
            section="Introduction",
            metadata={"author": "Test"},
            approval_status="approved"
        )
        self.assertEqual(doc.title, "Test Document")
        self.assertEqual(doc.approval_status, "approved")
        self.assertEqual(doc.metadata["author"], "Test")

        # Check that chunks were created
        chunks = KnowledgeChunk.objects.filter(document=doc)
        self.assertEqual(chunks.count(), 1)  # One chunk because the text is short and no double newline
        chunk = chunks.first()
        self.assertIn("test document", chunk.content.lower())

    def test_chunking_paragraph(self):
        from .chunking import chunk_by_paragraph
        text = "First paragraph.\n\nSecond paragraph.\n\nThird paragraph."
        chunks = chunk_by_paragraph(text)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0], "First paragraph.")
        self.assertEqual(chunks[1], "Second paragraph.")
        self.assertEqual(chunks[2], "Third paragraph.")

    def test_search_chunks(self):
        # Ingest a document
        doc = ingest_document(
            title="Search Test",
            source="Test Source",
            content="The quick brown fox jumps over the lazy dog.",
            approval_status="approved"
        )
        # Search for a term
        results = search_chunks("quick brown fox", limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['document_id'], doc.id)
        self.assertIn("quick brown fox", results[0]['content'].lower())

    def test_search_documents(self):
        doc = ingest_document(
            title="Another Test",
            source="Another Source",
            content="Lorem ipsum dolor sit amet.",
            approval_status="approved"
        )
        results = search_documents("lorem ipsum", limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['document_id'], doc.id)
        self.assertIn("lorem ipsum", results[0]['content'].lower())

    def test_approval_status_filter(self):
        # Ingest two documents with different approval status
        doc1 = ingest_document(
            title="Pending Doc",
            source="Source",
            content="Pending content.",
            approval_status="pending"
        )
        doc2 = ingest_document(
            title="Approved Doc",
            source="Source",
            content="Approved content.",
            approval_status="approved"
        )
        # Search with filter for approved
        results = search_chunks("content", filters={"approval_status": "approved"}, limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['document_id'], doc2.id)
        # Search with filter for pending
        results = search_chunks("content", filters={"approval_status": "pending"}, limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['document_id'], doc1.id)

    def test_metadata_preservation(self):
        metadata = {"key": "value", "number": 42}
        doc = ingest_document(
            title="Metadata Test",
            source="Test Source",
            content="Test content.",
            metadata=metadata,
            approval_status="approved"
        )
        self.assertEqual(doc.metadata, metadata)
        # Chunk metadata should be empty by default
        chunk = KnowledgeChunk.objects.filter(document=doc).first()
        self.assertEqual(chunk.metadata, {})

