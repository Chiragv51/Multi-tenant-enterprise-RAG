"""tests/load/benchmark_rag.py — Async concurrency & latency benchmark (T19).

Measures p50, p95, p99 latency and throughput against the FastAPI ASGI app
(or a live base URL via --url http://localhost:8000).
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time

from httpx import ASGITransport, AsyncClient

from app.main import app


async def run_benchmark(
    concurrency: int = 20,
    total_requests: int = 100,
    base_url: str | None = None,
) -> dict[str, float]:
    latencies_ms: list[float] = []
    errors = 0
    sem = asyncio.Semaphore(concurrency)

    if base_url:
        client = AsyncClient(base_url=base_url, timeout=10.0)
    else:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async with client:

        async def _one() -> None:
            nonlocal errors
            async with sem:
                t0 = time.perf_counter()
                try:
                    resp = await client.get("/metrics")
                    if resp.status_code >= 500:
                        errors += 1
                except Exception:
                    errors += 1
                finally:
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        t_start = time.perf_counter()
        await asyncio.gather(*[_one() for _ in range(total_requests)])
        elapsed = time.perf_counter() - t_start

    latencies_ms.sort()
    p50 = statistics.median(latencies_ms)
    p95 = latencies_ms[min(len(latencies_ms) - 1, int(0.95 * len(latencies_ms)))]
    p99 = latencies_ms[min(len(latencies_ms) - 1, int(0.99 * len(latencies_ms)))]
    rps = total_requests / max(elapsed, 1e-6)
    return {
        "total_requests": float(total_requests),
        "concurrency": float(concurrency),
        "errors": float(errors),
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "p99_ms": round(p99, 2),
        "throughput_rps": round(rps, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="RAG API concurrency benchmark")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--url", type=str, default=None)
    args = parser.parse_args()

    results = asyncio.run(
        run_benchmark(
            concurrency=args.concurrency,
            total_requests=args.requests,
            base_url=args.url,
        )
    )
    for k, v in results.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
