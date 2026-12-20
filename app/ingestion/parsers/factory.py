"""app/ingestion/parsers/factory.py — Extensible Parser Registry and Factory (T7)."""

from __future__ import annotations

from pathlib import Path

from app.ingestion.parsers.base import BaseParser, UnsupportedFormatError
from app.ingestion.parsers.docx_parser import DOCXParser
from app.ingestion.parsers.html_parser import HTMLParser
from app.ingestion.parsers.markdown_parser import MarkdownParser
from app.ingestion.parsers.pdf_parser import PDFParser

SUPPORTED_EXTENSIONS = {
    ".pdf": PDFParser,
    ".docx": DOCXParser,
    ".md": MarkdownParser,
    ".markdown": MarkdownParser,
    ".html": HTMLParser,
    ".htm": HTMLParser,
}

SUPPORTED_MIME_TYPES = {
    "application/pdf": PDFParser,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DOCXParser,
    "text/markdown": MarkdownParser,
    "text/x-markdown": MarkdownParser,
    "text/html": HTMLParser,
}

# Registry for custom/future format extensions
_CUSTOM_PARSERS: dict[str, type[BaseParser]] = {}


def register_parser(extension: str, parser_cls: type[BaseParser]) -> None:
    """Register or override a parser for a given file extension."""
    norm_ext = (
        extension.lower() if extension.startswith(".") else f".{extension.lower()}"
    )
    _CUSTOM_PARSERS[norm_ext] = parser_cls


def get_parser(filename: str | None = None, mime_type: str | None = None) -> BaseParser:
    """Resolve and instantiate the appropriate parser for a file."""
    ext = Path(filename).suffix.lower() if filename else ""

    # 1. Custom extensions first
    if ext and ext in _CUSTOM_PARSERS:
        return _CUSTOM_PARSERS[ext]()

    # 2. Standard extension map
    if ext and ext in SUPPORTED_EXTENSIONS:
        return SUPPORTED_EXTENSIONS[ext]()

    # 3. MIME type fallback
    if mime_type and mime_type.lower() in SUPPORTED_MIME_TYPES:
        return SUPPORTED_MIME_TYPES[mime_type.lower()]()

    supported_list = sorted(
        list(SUPPORTED_EXTENSIONS.keys()) + list(_CUSTOM_PARSERS.keys())
    )
    raise UnsupportedFormatError(
        f"Unsupported file format '{ext or filename or mime_type}'. Supported extensions are: {', '.join(supported_list)}"
    )
