"""
Safe rubric / guideline document text extraction for AI Dynamic Form Drafting.
Strictly validates file extension, size (<= 5 MB), and magic bytes before parsing.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi import HTTPException

MAX_DOC_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_EXTRACTED_CHARS = 24_000
ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md"})


def extract_rubric_text(filename: str, content: bytes) -> tuple[str, list[str]]:
    """
    Validate and extract plain text (+ table text for DOCX) from an uploaded
    rubric file. Returns (extracted_text, warnings).
    """
    warnings: list[str] = []
    safe_name = Path(filename or "document.txt").name
    ext = Path(safe_name).suffix.lower()

    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext or 'unknown'}'. Allowed formats: PDF, DOCX, TXT, MD.",
        )

    if not content:
        raise HTTPException(status_code=400, detail="Uploaded document is empty.")

    if len(content) > MAX_DOC_BYTES:
        raise HTTPException(
            status_code=400,
            detail="Document exceeds the 5 MB limit for AI form extraction.",
        )

    # Magic-byte verification to prevent spoofed binaries/scripts
    if ext == ".pdf":
        if not content.startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="Invalid PDF file header.")
        text = _extract_pdf(content)
    elif ext == ".docx":
        if not content.startswith(b"PK\x03\x04"):
            raise HTTPException(status_code=400, detail="Invalid DOCX archive header.")
        text = _extract_docx(content)
    else:
        if b"\x00" in content[:1024]:
            raise HTTPException(status_code=400, detail="Binary content detected in text file.")
        text = content.decode("utf-8", errors="replace")

    cleaned = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail="Could not extract readable text from this document (scanned image PDFs need OCR first).",
        )

    if len(cleaned) > MAX_EXTRACTED_CHARS:
        cleaned = cleaned[:MAX_EXTRACTED_CHARS]
        warnings.append(
            f"Document was truncated to the first {MAX_EXTRACTED_CHARS:,} characters to fit the LLM context window."
        )

    return cleaned, warnings


def _extract_pdf(content: bytes) -> str:
    # Prefer pypdf if installed; fall back to pymupdf (fitz)
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(BytesIO(content))
        parts = [(page.extract_text() or "") for page in reader.pages]
        return "\n\n".join(p for p in parts if p.strip())
    except ImportError:
        pass

    try:
        import pymupdf  # type: ignore

        with pymupdf.open(stream=content, filetype="pdf") as doc:
            return "\n\n".join(page.get_text("text") for page in doc)
    except ImportError as exc:
        raise HTTPException(
            status_code=500,
            detail="PDF extraction library (pypdf or pymupdf) is not installed on the server.",
        ) from exc


def _extract_docx(content: bytes) -> str:
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise HTTPException(
            status_code=500,
            detail="DOCX extraction library (python-docx) is not installed on the server.",
        ) from exc

    doc = Document(BytesIO(content))
    chunks: list[str] = []
    for p in doc.paragraphs:
        if p.text and p.text.strip():
            chunks.append(p.text.strip())
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                chunks.append(" | ".join(cells))
    return "\n".join(chunks)
