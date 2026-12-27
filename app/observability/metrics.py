"""app/observability/metrics.py — Prometheus metrics definitions (T18)."""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

HTTP_REQUESTS_TOTAL = Counter(
    "rag_http_requests_total",
    "Total HTTP requests processed",
    ["method", "path", "status"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "rag_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

RETRIEVAL_DURATION_SECONDS = Histogram(
    "rag_retrieval_duration_seconds",
    "Retrieval latency in seconds",
    ["mode"],
    buckets=(0.01, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0),
)

LLM_TOKENS_TOTAL = Counter(
    "rag_llm_tokens_total",
    "Total LLM tokens consumed",
    ["direction"],
)

CACHE_EVENTS_TOTAL = Counter(
    "rag_cache_events_total",
    "Query cache hit/miss counts",
    ["outcome"],
)

RATE_LIMITED_TOTAL = Counter(
    "rag_rate_limited_total",
    "Total requests rejected by rate limiter",
    ["scope"],
)


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Return Prometheus text payload and content type."""
    return generate_latest(), CONTENT_TYPE_LATEST
