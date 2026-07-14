"""Ingest layer: one reader per source format, all producing DocumentIR.

Adding a new source (ticket-log CSV, email export, DOCX, ...) = one new module
implementing `read(path, **opts) -> DocumentIR`. Nothing downstream changes.
"""
from pathlib import Path

from ..ir import DocumentIR


def read_auto(path: str, **opts) -> DocumentIR:
    """Dispatch on file type. PDFs get BOTH native + OCR ingestion elsewhere
    (see pipeline) — this helper covers the simple single-reader cases."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        from .native_reader import read as read_native
        return read_native(path, **opts)
    if suffix in (".txt", ".log", ".md"):
        from .text_reader import read as read_text
        return read_text(path, **opts)
    raise ValueError(f"No reader for {suffix!r} files (add one in pii_redactor/ingest/)")
