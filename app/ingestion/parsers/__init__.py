"""app/ingestion/parsers/__init__.py — Document parsers package."""

from app.ingestion.parsers.base import (
    BaseParser,
    CorruptedDocumentError,
    EmptyDocumentError,
    ParsedDocument,
    ParsedPage,
    ParserError,
    UnsupportedFormatError,
)
from app.ingestion.parsers.docx_parser import DOCXParser
from app.ingestion.parsers.factory import get_parser, register_parser
from app.ingestion.parsers.html_parser import HTMLParser
from app.ingestion.parsers.markdown_parser import MarkdownParser
from app.ingestion.parsers.pdf_parser import PDFParser

__all__ = [
    "BaseParser",
    "ParsedDocument",
    "ParsedPage",
    "ParserError",
    "CorruptedDocumentError",
    "EmptyDocumentError",
    "UnsupportedFormatError",
    "PDFParser",
    "DOCXParser",
    "MarkdownParser",
    "HTMLParser",
    "get_parser",
    "register_parser",
]
