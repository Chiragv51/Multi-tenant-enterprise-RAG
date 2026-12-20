"""app/ingestion/parsers/pdf_parser.py — PDF Document Parser (T7)."""

from __future__ import annotations

import io
import re

import pypdf

from app.ingestion.parsers.base import (
    BaseParser,
    CorruptedDocumentError,
    EmptyDocumentError,
    ParsedDocument,
    ParsedPage,
)


class PDFParser(BaseParser):
    """Extracts text and page-level metadata from PDF documents using pypdf."""

    def parse(self, content: bytes, filename: str) -> ParsedDocument:
        if not content:
            raise EmptyDocumentError(f"PDF file '{filename}' is empty (0 bytes).")

        try:
            reader = pypdf.PdfReader(io.BytesIO(content))
        except Exception as err:
            raise CorruptedDocumentError(
                f"Failed to read PDF '{filename}': File is corrupted or invalid."
            ) from err

        if reader.is_encrypted:
            try:
                # Attempt empty password decryption
                reader.decrypt("")
            except Exception as err:
                raise CorruptedDocumentError(
                    f"PDF '{filename}' is password protected and cannot be parsed."
                ) from err

        pages: list[ParsedPage] = []
        combined_text_parts: list[str] = []

        for idx, page in enumerate(reader.pages):
            page_num = idx + 1
            try:
                page_text = page.extract_text() or ""
            except Exception as err:
                raise CorruptedDocumentError(
                    f"Corrupted page data on page {page_num} of '{filename}': {err}"
                ) from err

            # Clean and normalize extracted text
            normalized = re.sub(r"[ \t]+", " ", page_text).strip()
            if normalized:
                pages.append(
                    ParsedPage(
                        page_number=page_num,
                        text=normalized,
                        metadata={"page": page_num, "source": filename},
                    )
                )
                combined_text_parts.append(normalized)

        full_text = "\n\n".join(combined_text_parts).strip()
        if not full_text:
            raise EmptyDocumentError(f"PDF '{filename}' contains no extractable text.")

        metadata = {
            "source": filename,
            "total_pages": len(reader.pages),
            "extracted_pages": len(pages),
        }

        return ParsedDocument(text=full_text, pages=pages, metadata=metadata)
