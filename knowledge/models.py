from django.db import models
from django.utils import timezone


class KnowledgeDocument(models.Model):
    """
    Represents a knowledge document (e.g., a trading methodology guide, options education article).
    """
    title = models.CharField(max_length=255)
    source = models.CharField(max_length=255, help_text="Original source of the document (e.g., book, website, internal memo)")
    source_type = models.CharField(max_length=50, blank=True, help_text="Type of source (e.g., book, webpage, PDF, internal)")
    version = models.CharField(max_length=50, blank=True, help_text="Version identifier of the document")
    section = models.CharField(max_length=255, blank=True, help_text="Section or chapter within the source")
    content = models.TextField(help_text="Full content of the document")
    metadata = models.JSONField(blank=True, null=True, help_text="Additional metadata as JSON")
    approval_status = models.CharField(
        max_length=20,
        choices=[
            ('pending', 'Pending Review'),
            ('approved', 'Approved'),
            ('rejected', 'Rejected'),
        ],
        default='pending',
        help_text="Approval status of the document"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title


class KnowledgeChunk(models.Model):
    """
    Represents a chunk of a KnowledgeDocument, used for retrieval.
    """
    document = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name='chunks')
    chunk_id = models.CharField(max_length=255, help_text="Unique identifier for the chunk within the document")
    content = models.TextField(help_text="Content of the chunk")
    section = models.CharField(max_length=255, blank=True, help_text="Section or chapter this chunk belongs to")
    metadata = models.JSONField(blank=True, null=True, help_text="Metadata specific to this chunk")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('document', 'chunk_id')

    def __str__(self):
        return f"{self.document.title} - chunk {self.chunk_id}"
