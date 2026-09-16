import re
from typing import List, Dict


def chunk_by_paragraph(text: str) -> List[str]:
    """
    Split text into chunks by double newline (paragraph).
    Strips each chunk and ignores empty chunks.
    """
    # Normalize newlines
    text = re.sub(r'\r\n', '\n', text)
    # Split by two or more newlines
    paragraphs = re.split(r'\n{2,}', text)
    # Strip whitespace and filter empty
    chunks = [p.strip() for p in paragraphs if p.strip()]
    return chunks


def chunk_by_heading_then_paragraph(text: str) -> List[Dict[str, str]]:
    """
    More advanced chunking that attempts to preserve heading hierarchy.
    Returns a list of dicts with keys: 'heading', 'content'.
    This is a simple implementation: lines starting with '#' are considered headings.
    We'll group content under the most recent heading.
    """
    lines = text.split('\n')
    chunks = []
    current_heading = ""
    current_content = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith('#'):
            # If we have accumulated content, save it as a chunk
            if current_content:
                chunks.append({
                    'heading': current_heading,
                    'content': '\n'.join(current_content).strip()
                })
                current_content = []
            current_heading = stripped
        else:
            current_content.append(line)

    # Add the last chunk
    if current_content:
        chunks.append({
            'heading': current_heading,
            'content': '\n'.join(current_content).strip()
        })

    # If no headings found, fall back to paragraph chunking
    if not chunks:
        return [{'heading': '', 'content': c} for c in chunk_by_paragraph(text)]

    return chunks


def simple_chunk(text: str, max_chars: int = 1000) -> List[str]:
    """
    Simple fixed-size chunking (not recommended for semantic preservation).
    Splits text into chunks of max_chars characters, trying to break at spaces.
    """
    words = text.split()
    chunks = []
    current_chunk = []
    current_length = 0

    for word in words:
        if current_length + len(word) + 1 > max_chars:
            chunks.append(' '.join(current_chunk))
            current_chunk = [word]
            current_length = len(word)
        else:
            current_chunk.append(word)
            current_length += len(word) + 1

    if current_chunk:
        chunks.append(' '.join(current_chunk))

    return chunks
