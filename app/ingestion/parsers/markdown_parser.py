"""app/ingestion/parsers/markdown_parser.py — Markdown Document Parser (T7)."""

from __future__ import annotations

import re

from app.ingestion.parsers.base import (
    BaseParser,
    CorruptedDocumentError,
    EmptyDocumentError,
    ParsedDocument,
    ParsedPage,
)


class MarkdownParser(BaseParser):
    """Extracts clean text and structural sections from Markdown documents."""

    def parse(self, content: bytes, filename: str) -> ParsedDocument:
        if not content:
            raise EmptyDocumentError(f"Markdown file '{filename}' is empty (0 bytes).")

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = content.decode("latin-1")
            except Exception as err:
                raise CorruptedDocumentError(
                    f"Markdown '{filename}' cannot be decoded: {err}"
                ) from err

        normalized = text.strip()
        if not normalized:
            raise EmptyDocumentError(
                f"Markdown '{filename}' contains no extractable text."
            )

        # Sectioning by Markdown headers (# Heading)
        lines = normalized.splitlines()
        pages: list[ParsedPage] = []
        current_section: list[str] = []
        page_idx = 1
        current_heading = "Introduction"

        for line in lines:
            header_match = re.match(r"^(#{1,3})\s+(.*)$", line)
            if header_match and current_section:
                sec_text = "\n".join(current_section).strip()
                if sec_text:
                    pages.append(
                        ParsedPage(
                            page_number=page_idx,
                            text=sec_text,
                            metadata={
                                "section": page_idx,
                                "heading": current_heading,
                                "source": filename,
                            },
                        )
                    )
                    page_idx += 1
                current_section = [line]
                current_heading = header_match.group(2).strip()
            else:
                current_section.append(line)

        if current_section:
            sec_text = "\n".join(current_section).strip()
            if sec_text:
                pages.append(
                    ParsedPage(
                        page_number=page_idx,
                        text=sec_text,
                        metadata={
                            "section": page_idx,
                            "heading": current_heading,
                            "source": filename,
                        },
                    )
                )

        if not pages:
            pages.append(
                ParsedPage(
                    page_number=1,
                    text=normalized,
                    metadata={"section": 1, "source": filename},
                )
            )

        metadata = {
            "source": filename,
            "format": "markdown",
            "total_sections": len(pages),
        }

        return ParsedDocument(text=normalized, pages=pages, metadata=metadata)
