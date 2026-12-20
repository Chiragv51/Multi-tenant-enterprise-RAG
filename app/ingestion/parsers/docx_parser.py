"""app/ingestion/parsers/docx_parser.py — DOCX Document Parser (T7)."""

from __future__ import annotations

import io
import re

import docx

from app.ingestion.parsers.base import (
    BaseParser,
    CorruptedDocumentError,
    EmptyDocumentError,
    ParsedDocument,
    ParsedPage,
)


class DOCXParser(BaseParser):
    """Extracts text, paragraphs, and tables from DOCX documents using python-docx."""

    def parse(self, content: bytes, filename: str) -> ParsedDocument:
        if not content:
            raise EmptyDocumentError(f"DOCX file '{filename}' is empty (0 bytes).")

        try:
            doc = docx.Document(io.BytesIO(content))
        except Exception as err:
            raise CorruptedDocumentError(
                f"Failed to read DOCX '{filename}': File is corrupted or invalid."
            ) from err

        text_parts: list[str] = []
        pages: list[ParsedPage] = []
        current_section_lines: list[str] = []
        section_idx = 1

        # Extract text from paragraphs
        for para in doc.paragraphs:
            clean = para.text.strip()
            if clean:
                current_section_lines.append(clean)
                text_parts.append(clean)

            # Split logical sections if paragraph has page break or section heading
            if len(current_section_lines) >= 30:
                sec_text = "\n".join(current_section_lines)
                pages.append(
                    ParsedPage(
                        page_number=section_idx,
                        text=sec_text,
                        metadata={"section": section_idx, "source": filename},
                    )
                )
                current_section_lines = []
                section_idx += 1

        # Extract text from tables
        for table in doc.tables:
            table_lines: list[str] = []
            for row in table.rows:
                row_cells = [
                    cell.text.strip() for cell in row.cells if cell.text.strip()
                ]
                if row_cells:
                    table_lines.append(" | ".join(row_cells))
            if table_lines:
                tbl_text = "\n".join(table_lines)
                current_section_lines.append(tbl_text)
                text_parts.append(tbl_text)

        if current_section_lines:
            sec_text = "\n".join(current_section_lines)
            pages.append(
                ParsedPage(
                    page_number=section_idx,
                    text=sec_text,
                    metadata={"section": section_idx, "source": filename},
                )
            )

        full_text = "\n\n".join(text_parts).strip()
        full_text = re.sub(r"[ \t]+", " ", full_text)

        if not full_text:
            raise EmptyDocumentError(f"DOCX '{filename}' contains no extractable text.")

        metadata = {
            "filename": filename,
            "source": filename,
            "total_sections": len(pages),
            "paragraphs_count": len(doc.paragraphs),
            "tables_count": len(doc.tables),
        }

        return ParsedDocument(text=full_text, pages=pages, metadata=metadata)
