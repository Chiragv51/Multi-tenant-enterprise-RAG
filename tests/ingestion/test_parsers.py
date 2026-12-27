"""tests/ingestion/test_parsers.py — Unit tests for document parsers (T7).

Verifies:
- PDFParser: multi-page text extraction, page metadata.
- DOCXParser: paragraphs and tables extraction.
- MarkdownParser: header parsing, structural sections, metadata.
- HTMLParser: tags stripping, structural preservation, script removal.
- ParserFactory: format detection via filename and mime-type.
- Error handling: EmptyDocumentError, CorruptedDocumentError, UnsupportedFormatError.
"""

from __future__ import annotations

import io

import docx
import pytest
from reportlab.pdfgen import canvas

from app.ingestion.parsers.base import (
    CorruptedDocumentError,
    EmptyDocumentError,
    UnsupportedFormatError,
)
from app.ingestion.parsers.docx_parser import DOCXParser
from app.ingestion.parsers.factory import get_parser
from app.ingestion.parsers.html_parser import HTMLParser
from app.ingestion.parsers.markdown_parser import MarkdownParser
from app.ingestion.parsers.pdf_parser import PDFParser


def create_sample_pdf_bytes() -> bytes:
    """Generate in-memory valid 2-page PDF with extractable text."""
    stream = io.BytesIO()
    c = canvas.Canvas(stream)
    c.drawString(100, 750, "Page 1 multi-tenant architecture")
    c.showPage()
    c.drawString(100, 750, "Page 2 row-level security isolation")
    c.showPage()
    c.save()
    return stream.getvalue()


def create_sample_docx_bytes() -> bytes:
    """Generate in-memory valid DOCX with headings, paragraphs, and tables."""
    doc = docx.Document()
    doc.add_heading("Sprint 2 Specification", level=1)
    doc.add_paragraph("This is a paragraph about ingestion.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Key"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "TenantID"
    table.cell(1, 1).text = "UUID4"
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def test_pdf_parser_success():
    raw_pdf = create_sample_pdf_bytes()
    parser = PDFParser()
    result = parser.parse(raw_pdf, filename="sample.pdf")
    assert result.page_count == 2
    assert len(result.pages) == 2
    assert "Page 1" in result.pages[0].text
    assert "Page 2" in result.pages[1].text
    assert result.pages[0].page_number == 1
    assert result.pages[1].page_number == 2


def test_pdf_parser_empty_and_corrupt():
    parser = PDFParser()
    with pytest.raises(EmptyDocumentError):
        parser.parse(b"", filename="empty.pdf")

    with pytest.raises(CorruptedDocumentError):
        parser.parse(b"not a valid pdf data", filename="corrupt.pdf")


def test_docx_parser_success():
    raw_docx = create_sample_docx_bytes()
    parser = DOCXParser()
    result = parser.parse(raw_docx, filename="spec.docx")
    assert "Sprint 2 Specification" in result.text
    assert "This is a paragraph about ingestion." in result.text
    assert "TenantID" in result.text
    assert result.metadata["filename"] == "spec.docx"


def test_docx_parser_empty_and_corrupt():
    parser = DOCXParser()
    with pytest.raises(EmptyDocumentError):
        parser.parse(b"", filename="empty.docx")

    with pytest.raises(CorruptedDocumentError):
        parser.parse(b"corrupted docx stream", filename="corrupt.docx")


def test_markdown_parser_success():
    raw_md = (
        b"# Architecture Overview\n\n"
        b"The multi-tenant RAG platform enforces RLS.\n\n"
        b"## Storage Pipeline\n\n"
        b"Files are stored with tenant prefix.\n"
    )
    parser = MarkdownParser()
    result = parser.parse(raw_md, filename="doc.md")
    assert "Architecture Overview" in result.text
    assert "The multi-tenant RAG platform enforces RLS." in result.text
    assert len(result.pages) >= 1
    assert result.metadata["format"] == "markdown"


def test_markdown_parser_empty():
    parser = MarkdownParser()
    with pytest.raises(EmptyDocumentError):
        parser.parse(b"   \n\n  ", filename="empty.md")


def test_html_parser_success():
    raw_html = (
        b"<!DOCTYPE html><html><head><title>Test Page</title>"
        b"<script>alert('malicious')</script><style>body {color:red}</style></head>"
        b"<body><h1>Welcome</h1><p>Enterprise search is live.</p></body></html>"
    )
    parser = HTMLParser()
    result = parser.parse(raw_html, filename="page.html")
    assert "Welcome" in result.text
    assert "Enterprise search is live." in result.text
    # Script and style content must be stripped
    assert "alert" not in result.text
    assert "color:red" not in result.text
    assert result.metadata["title"] == "Test Page"


def test_html_parser_empty():
    parser = HTMLParser()
    with pytest.raises(EmptyDocumentError):
        parser.parse(b"<html><body></body></html>", filename="empty.html")


def test_parser_factory_resolution():
    assert isinstance(get_parser("report.pdf"), PDFParser)
    assert isinstance(get_parser("document.docx"), DOCXParser)
    assert isinstance(get_parser("notes.md"), MarkdownParser)
    assert isinstance(get_parser("notes.markdown"), MarkdownParser)
    assert isinstance(get_parser("index.html"), HTMLParser)
    assert isinstance(get_parser("page.htm"), HTMLParser)

    # Resolution by mime_type fallback
    assert isinstance(get_parser(mime_type="application/pdf"), PDFParser)
    assert isinstance(get_parser(mime_type="text/markdown"), MarkdownParser)

    with pytest.raises(UnsupportedFormatError):
        get_parser("unsupported.exe")
