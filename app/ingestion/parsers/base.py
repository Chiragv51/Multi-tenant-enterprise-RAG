"""app/ingestion/parsers/base.py — Abstract Parser Interface and Data Structures (T7)."""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


class ParserError(Exception):
    """Base exception for parsing failures."""


class CorruptedDocumentError(ParserError):
    """Raised when document binary content is malformed or unreadable."""


class EmptyDocumentError(ParserError):
    """Raised when document content is 0-byte or yields no extractable text."""


class UnsupportedFormatError(ParserError):
    """Raised when file extension or MIME type is not supported."""


@dataclass
class ParsedPage:
    """Represents text extracted from a specific page or section."""

    page_number: int
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    """Consolidated representation of parsed document content."""

    text: str
    pages: list[ParsedPage] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def total_pages(self) -> int:
        return len(self.pages)

    @property
    def page_count(self) -> int:
        return len(self.pages)


class BaseParser(abc.ABC):
    """Abstract document parser interface."""

    @abc.abstractmethod
    def parse(self, content: bytes, filename: str) -> ParsedDocument:
        """Parse raw file bytes into a normalized ParsedDocument structure.

        Args:
            content: Raw document bytes.
            filename: Original filename (for extension or metadata detection).

        Returns:
            ParsedDocument with extracted clean text and page numbers where applicable.

        Raises:
            EmptyDocumentError: If document is empty.
            CorruptedDocumentError: If parsing fails due to bad bytes.
            ParserError: For generic parsing errors.
        """
        raise NotImplementedError
