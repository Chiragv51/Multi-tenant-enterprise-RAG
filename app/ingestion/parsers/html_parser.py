"""app/ingestion/parsers/html_parser.py — HTML Document Parser (T7)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser as StandardHTMLParser

from app.ingestion.parsers.base import (
    BaseParser,
    CorruptedDocumentError,
    EmptyDocumentError,
    ParsedDocument,
    ParsedPage,
)


class _HTMLTextExtractor(StandardHTMLParser):
    """Internal HTML parser that strips script/style tags and extracts structured text."""

    def __init__(self) -> None:
        super().__init__()
        self._ignore_tags = {"script", "style", "noscript", "svg", "head"}
        self._current_ignore: int = 0
        self.text_chunks: list[str] = []
        self.sections: list[tuple[str, str]] = []  # (heading, text)
        self._current_heading: str = "Overview"
        self._current_section_lines: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in self._ignore_tags:
            self._current_ignore += 1
        elif tag_lower in ("h1", "h2", "h3"):
            if self._current_section_lines:
                sec_text = " ".join(self._current_section_lines).strip()
                if sec_text:
                    self.sections.append((self._current_heading, sec_text))
                self._current_section_lines = []

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in self._ignore_tags and self._current_ignore > 0:
            self._current_ignore -= 1
        elif tag_lower in ("p", "div", "br", "li", "tr"):
            self._current_section_lines.append("\n")

    def handle_data(self, data: str) -> None:
        if self._current_ignore == 0:
            clean = data.strip()
            if clean:
                self._current_section_lines.append(clean)
                self.text_chunks.append(clean)

    def finish(self) -> None:
        if self._current_section_lines:
            sec_text = " ".join(self._current_section_lines).strip()
            if sec_text:
                self.sections.append((self._current_heading, sec_text))
            self._current_section_lines = []


class HTMLParser(BaseParser):
    """Extracts clean text and structural sections from HTML documents."""

    def parse(self, content: bytes, filename: str) -> ParsedDocument:
        if not content:
            raise EmptyDocumentError(f"HTML file '{filename}' is empty (0 bytes).")

        try:
            raw_html = content.decode("utf-8")
        except UnicodeDecodeError:
            try:
                raw_html = content.decode("latin-1")
            except Exception as err:
                raise CorruptedDocumentError(
                    f"HTML '{filename}' cannot be decoded: {err}"
                ) from err

        extractor = _HTMLTextExtractor()
        try:
            extractor.feed(raw_html)
            extractor.finish()
        except Exception as err:
            raise CorruptedDocumentError(
                f"HTML parsing failed for '{filename}': {err}"
            ) from err

        title_match = re.search(
            r"<title[^>]*>(.*?)</title>", raw_html, re.IGNORECASE | re.DOTALL
        )
        title = html.unescape(title_match.group(1).strip()) if title_match else filename

        pages: list[ParsedPage] = []
        combined_text_parts: list[str] = []

        for idx, (heading, sec_text) in enumerate(extractor.sections, start=1):
            clean_text = html.unescape(sec_text)
            clean_text = re.sub(r"[ \t]+", " ", clean_text).strip()
            if clean_text:
                pages.append(
                    ParsedPage(
                        page_number=idx,
                        text=clean_text,
                        metadata={
                            "section": idx,
                            "heading": heading,
                            "source": filename,
                        },
                    )
                )
                combined_text_parts.append(clean_text)

        full_text = "\n\n".join(combined_text_parts).strip()
        if not full_text:
            raise EmptyDocumentError(f"HTML '{filename}' contains no extractable text.")

        metadata = {
            "source": filename,
            "filename": filename,
            "title": title,
            "format": "html",
            "total_sections": len(pages),
        }

        return ParsedDocument(text=full_text, pages=pages, metadata=metadata)
