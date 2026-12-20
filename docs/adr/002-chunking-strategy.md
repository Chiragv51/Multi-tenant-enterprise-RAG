# ADR-002: Chunking Strategy — Fixed-Size vs Recursive vs Heading-Aware

- **Context:** Enterprise PDFs, DOCX, Markdown, and HTML documents contain sections, headings, and page boundaries that must be preserved for accurate citations.
- **Options:** (1) Fixed-size character windows; (2) Recursive boundary splitting; (3) Page- and heading-aware recursive chunking.
- **Decision:** Page- and heading-aware recursive splitting (`DocumentChunker`, 1000 chars / ~500-800 tokens target, 10-15% overlap) preserving `page` and section metadata.
- **Trade-offs:** Slightly more complex parser/chunker logic than fixed-size windows, but prevents mid-sentence splits and preserves exact page citations.
