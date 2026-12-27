"""app/api/v1/ask.py — Grounded RAG Q&A and SSE streaming endpoint (T14, T15, T16)."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import enforce_rate_limit
from app.core.tenant import TenantContext
from app.db.models import UsageEvent
from app.db.session import AsyncSessionLocal, get_current_tenant_db, set_tenant_context
from app.observability.metrics import (
    CACHE_EVENTS_TOTAL,
    LLM_TOKENS_TOTAL,
    RETRIEVAL_DURATION_SECONDS,
)
from app.retrieval.cache import query_cache
from app.retrieval.qa import (
    ABSTAIN_MARKER,
    build_rag_prompt,
    chunks_to_citations,
    estimate_tokens,
    filter_relevant_chunks,
    get_llm_client,
)
from app.retrieval.service import RetrievalService
from app.schemas.ask import AskRequest, AskResponse, TokenUsage

logger = logging.getLogger("api.ask")

router = APIRouter(prefix="", tags=["Ask"])


def _format_sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _record_usage(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    in_tokens: int,
    out_tokens: int,
    latency_ms: int,
    cost: float = 0.0,
) -> None:
    try:
        event = UsageEvent(
            tenant_id=tenant_id,
            user_id=user_id,
            query_tokens=in_tokens,
            answer_tokens=out_tokens,
            cost=cost,
            latency_ms=latency_ms,
        )
        session.add(event)
        await session.flush()
    except Exception as err:
        logger.warning("Failed to record usage_event: %s", err)


async def _record_usage_scoped(
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    in_tokens: int,
    out_tokens: int,
    latency_ms: int,
    cost: float = 0.0,
) -> None:
    """Persist a single UsageEvent inside a fresh, RLS-scoped rag_app transaction."""
    try:
        async with AsyncSessionLocal() as scoped_session:
            async with scoped_session.begin():
                await set_tenant_context(scoped_session, tenant_id)
                event = UsageEvent(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    query_tokens=in_tokens,
                    answer_tokens=out_tokens,
                    cost=cost,
                    latency_ms=latency_ms,
                )
                scoped_session.add(event)
    except Exception as err:
        logger.warning("Failed to record scoped usage_event: %s", err)


@router.post("/ask", status_code=status.HTTP_200_OK)
async def ask_question(
    req: AskRequest,
    request: Request,
    ctx: TenantContext = Depends(enforce_rate_limit),
    session: AsyncSession = Depends(get_current_tenant_db),
):
    """Answer user question using ACL-enforced hybrid retrieval, reranking, cache, and SSE."""
    start_ns = time.perf_counter_ns()
    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())

    # 1. Check tenant- and user-isolated Redis query cache (T16)
    cached_entry = await query_cache.get(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        question=req.question,
        top_k=req.top_k,
        document_ids=req.document_ids,
        rerank=req.rerank,
    )
    if cached_entry is not None:
        CACHE_EVENTS_TOTAL.labels(outcome="hit").inc()
        latency_ms = max(1, (time.perf_counter_ns() - start_ns) // 1_000_000)
        cached_answer = cached_entry.get("answer")
        cached_reason = cached_entry.get("reason")
        cached_citations = cached_entry.get("citations", [])
        cached_tokens = cached_entry.get("tokens", {"in": 0, "out": 0})

        await _record_usage(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            in_tokens=0,
            out_tokens=0,
            latency_ms=latency_ms,
        )

        if not req.stream:
            return JSONResponse(
                content=AskResponse(
                    answer=cached_answer,
                    reason=cached_reason,
                    citations=cached_citations,
                    request_id=request_id,
                    latency_ms=latency_ms,
                    tokens=TokenUsage(**cached_tokens),
                    cached=True,
                ).model_dump(by_alias=True)
            )

        async def cached_sse() -> AsyncIterator[str]:
            if cached_answer:
                yield _format_sse("token", {"text": cached_answer})
                yield _format_sse("citations", cached_citations)
                yield _format_sse(
                    "done",
                    {
                        "request_id": request_id,
                        "latency_ms": latency_ms,
                        "tokens": cached_tokens,
                        "cached": True,
                    },
                )
            else:
                yield _format_sse(
                    "done",
                    {
                        "answer": None,
                        "reason": cached_reason or "not_found",
                        "request_id": request_id,
                        "latency_ms": latency_ms,
                        "tokens": cached_tokens,
                        "cached": True,
                    },
                )

        return StreamingResponse(
            cached_sse(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Request-ID": request_id,
            },
        )

    # 2. Retrieve ACL-authorized chunks via hybrid search + optional rerank (T12, T13)
    CACHE_EVENTS_TOTAL.labels(outcome="miss").inc()
    ret_start = time.perf_counter()
    chunks = await RetrievalService.search_chunks_hybrid(
        session=session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        query_text=req.question,
        top_k=req.top_k,
        document_ids=req.document_ids,
        rerank=req.rerank,
    )
    RETRIEVAL_DURATION_SECONDS.labels(
        mode="hybrid_rerank" if req.rerank else "hybrid"
    ).observe(time.perf_counter() - ret_start)
    relevant_chunks = filter_relevant_chunks(req.question, chunks, min_token_overlap=1)

    # 3. Abstain immediately if no authorized relevant chunks exist (T14)
    if not relevant_chunks:
        latency_ms = max(1, (time.perf_counter_ns() - start_ns) // 1_000_000)
        await query_cache.set(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            question=req.question,
            top_k=req.top_k,
            document_ids=req.document_ids,
            rerank=req.rerank,
            payload={
                "answer": None,
                "reason": "not_found",
                "citations": [],
                "tokens": {"in": 0, "out": 0},
            },
        )
        await _record_usage(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            in_tokens=0,
            out_tokens=0,
            latency_ms=latency_ms,
        )

        if not req.stream:
            return JSONResponse(
                content=AskResponse(
                    answer=None,
                    reason="not_found",
                    citations=[],
                    request_id=request_id,
                    latency_ms=latency_ms,
                    tokens=TokenUsage(in_tokens=0, out_tokens=0),
                    cached=False,
                ).model_dump(by_alias=True)
            )

        async def abstain_sse() -> AsyncIterator[str]:
            yield _format_sse(
                "done",
                {
                    "answer": None,
                    "reason": "not_found",
                    "request_id": request_id,
                    "latency_ms": latency_ms,
                    "tokens": {"in": 0, "out": 0},
                    "cached": False,
                },
            )

        return StreamingResponse(
            abstain_sse(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Request-ID": request_id,
            },
        )

    # 4. Build prompt with injection defense and validated citations
    system_prompt, user_prompt = build_rag_prompt(req.question, relevant_chunks)
    citations_models = chunks_to_citations(relevant_chunks)
    citations_data = [c.model_dump() for c in citations_models]
    llm = get_llm_client()

    if not req.stream:
        try:
            result = await llm.generate_answer(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                chunks=relevant_chunks,
                question=req.question,
            )
        except RuntimeError as err:
            logger.warning("LLM generation failed request_id=%s: %s", request_id, err)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="LLM provider temporarily unavailable.",
            ) from err
        latency_ms = max(1, (time.perf_counter_ns() - start_ns) // 1_000_000)
        tokens_dict = {
            "in": result.usage.in_tokens,
            "out": result.usage.out_tokens,
        }
        final_citations = [] if result.abstained else citations_data
        await query_cache.set(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            question=req.question,
            top_k=req.top_k,
            document_ids=req.document_ids,
            rerank=req.rerank,
            payload={
                "answer": result.answer,
                "reason": "not_found" if result.abstained else None,
                "citations": final_citations,
                "tokens": tokens_dict,
            },
        )
        LLM_TOKENS_TOTAL.labels(direction="in").inc(result.usage.in_tokens)
        LLM_TOKENS_TOTAL.labels(direction="out").inc(result.usage.out_tokens)
        await _record_usage(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            in_tokens=result.usage.in_tokens,
            out_tokens=result.usage.out_tokens,
            latency_ms=latency_ms,
        )
        return JSONResponse(
            content=AskResponse(
                answer=result.answer,
                reason="not_found" if result.abstained else None,
                citations=[] if result.abstained else citations_models,
                request_id=request_id,
                latency_ms=latency_ms,
                tokens=result.usage,
                cached=False,
            ).model_dump(by_alias=True)
        )

    # 5. SSE Streaming path (T15)
    async def event_stream() -> AsyncIterator[str]:
        collected_tokens: list[str] = []
        in_tokens = estimate_tokens(system_prompt) + estimate_tokens(user_prompt)
        usage_recorded = False
        try:
            async for token in llm.stream_answer(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                chunks=relevant_chunks,
                question=req.question,
            ):
                if await request.is_disconnected():
                    logger.info("SSE client disconnected request_id=%s", request_id)
                    return
                if token.strip() == ABSTAIN_MARKER and not collected_tokens:
                    latency_ms = max(
                        1, (time.perf_counter_ns() - start_ns) // 1_000_000
                    )
                    if not usage_recorded:
                        await _record_usage_scoped(
                            tenant_id=ctx.tenant_id,
                            user_id=ctx.user_id,
                            in_tokens=in_tokens,
                            out_tokens=0,
                            latency_ms=latency_ms,
                        )
                        usage_recorded = True
                    yield _format_sse(
                        "done",
                        {
                            "answer": None,
                            "reason": "not_found",
                            "request_id": request_id,
                            "latency_ms": latency_ms,
                            "tokens": {"in": in_tokens, "out": 0},
                            "cached": False,
                        },
                    )
                    return
                collected_tokens.append(token)
                yield _format_sse("token", {"text": token})

            full_answer = "".join(collected_tokens).strip()
            out_tokens = estimate_tokens(full_answer)
            latency_ms = max(1, (time.perf_counter_ns() - start_ns) // 1_000_000)
            tokens_dict = {"in": in_tokens, "out": out_tokens}
            LLM_TOKENS_TOTAL.labels(direction="in").inc(in_tokens)
            LLM_TOKENS_TOTAL.labels(direction="out").inc(out_tokens)

            await query_cache.set(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                question=req.question,
                top_k=req.top_k,
                document_ids=req.document_ids,
                rerank=req.rerank,
                payload={
                    "answer": full_answer,
                    "reason": None,
                    "citations": citations_data,
                    "tokens": tokens_dict,
                },
            )
            if not usage_recorded:
                await _record_usage_scoped(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    in_tokens=in_tokens,
                    out_tokens=out_tokens,
                    latency_ms=latency_ms,
                )
                usage_recorded = True

            yield _format_sse("citations", citations_data)
            yield _format_sse(
                "done",
                {
                    "request_id": request_id,
                    "latency_ms": latency_ms,
                    "tokens": tokens_dict,
                    "cached": False,
                },
            )
        except Exception as err:
            logger.exception("SSE stream error request_id=%s: %s", request_id, err)
            yield _format_sse(
                "error",
                {
                    "code": "STREAM_ERROR",
                    "message": "Failed while generating answer.",
                    "request_id": request_id,
                },
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Request-ID": request_id,
        },
    )
