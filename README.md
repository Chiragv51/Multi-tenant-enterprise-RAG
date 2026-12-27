# AegisRAG — Multi-Tenant Enterprise Knowledge Search (RAG) Platform

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-Cache%20%26%20Rate%20Limit-DC382D?logo=redis&logoColor=white)
![Groq](https://img.shields.io/badge/LLM-Groq%20GPT--OSS--120B-F55036)

A production-grade, multi-tenant enterprise RAG platform featuring strict tenant isolation with PostgreSQL Row-Level Security (`RLS` + `FORCE RLS`), permission-aware hybrid search (`pgvector` + `tsvector` RRF + reranking), grounded streaming SSE answers with clickable citations, and a Next.js SaaS dashboard.

---

## Architecture Diagram

```mermaid
flowchart LR
    UI["Next.js 16 SaaS Dashboard (Vercel)"] -->|"HTTPS + JWT / SSE"| API["FastAPI API (Render / Docker)"]
    API -->|"/v1/ask"| Cache["Redis / Upstash (Tenant-Isolated Cache & Rate Limit)"]
    Cache -->|Miss| Ret["Hybrid Retrieval: pgvector + tsvector RRF + Reranker"]
    Ret -->|"ACL EXISTS + RLS"| PG[("PostgreSQL 16 + pgvector (Supabase / Docker)")]
    Ret -->|"Prompt Defense + Citations"| LLM["Groq API (openai/gpt-oss-120b)"]
    API -->|"/v1/documents"| S3[("MinIO / Supabase S3 Storage")]
    API -->|"Async Queue / Inline Worker"| W["Ingestion Worker (PDF, DOCX, MD, HTML)"] --> PG
    API --> Obs["Prometheus /metrics + Structured JSON Logs"]
```

---

## Tech Stack

- **Frontend:** Next.js 16 (App Router), TypeScript, Tailwind CSS, Lucide Icons
- **Backend API:** FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), Alembic, Uvicorn
- **Database & Vector Search:** PostgreSQL 16 + `pgvector` + `tsvector` full-text search + `RLS` / `FORCE RLS`
- **Object Storage:** MinIO (Docker) / Supabase S3-compatible storage (`boto3` adapter)
- **Caching & Rate Limiting:** Redis / Upstash TLS (`rediss://`)
- **LLM & Embeddings:** Groq API (`openai/gpt-oss-120b`) with extractive fallback, lexical/cross-encoder reranking

---

## Key Features

- **Kernel-Level Tenant Isolation:** Every tenant-scoped table enforces PostgreSQL `RLS` and `FORCE ROW LEVEL SECURITY` via transaction-local `set_config('app.tenant_id', :tenant_id, true)` under least-privilege `NOSUPERUSER NOBYPASSRLS` roles (`rag_app`, `rag_platform_admin`).
- **Document ACL Pre-Filtering:** Supports `tenant_wide` and `restricted` (user/group) ACLs enforced prior to vector/lexical ranking.
- **Hybrid Retrieval & Grounded Streaming:** Combines dense vector similarity + BM25/tsvector with Reciprocal Rank Fusion (RRF), prompt-injection sanitization, abstention on insufficient evidence, and real-time SSE (`/v1/ask`) with clickable source citations.
- **Ingestion Pipeline:** Supports PDF, DOCX, Markdown, TXT, and HTML parsing, idempotent hashing, versioning, deletion, retry/DLQ, and both dedicated worker (`docker-compose.prod.yml`) and inline worker (`ENABLE_INLINE_WORKER=true`) modes.
- **SaaS Dashboard (`frontend/`):** Login/registration, overview metrics, document upload with live job polling, streaming AI chat with citation drawer, team & API key management, usage analytics, and settings.

---

## Local Setup

### 1. Environment Configuration

```bash
cp .env.example .env
```

Start PostgreSQL (`pgvector`), Redis, and MinIO:

```bash
docker compose up -d
docker compose ps
```

### 2. Backend Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

pip install --upgrade pip
pip install -e ".[dev]"

alembic upgrade head
python infra/postgres/apply_roles.py
python -m app.db.seed
```

Start the API and background worker:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
python -u -m app.ingestion.worker --poll-timeout 1
```

### 3. Frontend Setup

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000` (API docs at `http://localhost:8000/docs`).

---

## Free Cloud Deployment (₹0 Tier)

Deploy a live demo without modifying the enterprise Docker setup (`docker-compose.yml` / `docker-compose.prod.yml`):

- **Frontend:** Vercel Hobby (`frontend/`, `frontend/vercel.json`)
- **Backend + Inline Worker:** Render Free Web Service (`render.yaml`, `ENABLE_INLINE_WORKER=true`)
- **Database + Storage:** Supabase Free (`pgvector` + `infra/supabase/setup_demo_roles.sql` + S3-compatible storage)
- **Redis:** Upstash Free (`rediss://`, optional via `REDIS_REQUIRED=false`)
- **LLM:** Groq Free API (`GROQ_API_KEY`)

See the full step-by-step guide in [docs/CLOUD_DEMO_DEPLOYMENT.md](docs/CLOUD_DEMO_DEPLOYMENT.md) and environment template in `.env.demo.example`.

---

## API Documentation

- **Swagger UI:** `/docs`
- **ReDoc:** `/redoc`
- **Health Checks:** `GET /health/live`, `GET /health/ready`
- **Metrics:** `GET /metrics`

| Endpoint | Role | Purpose |
| --- | --- | --- |
| `POST /v1/auth/token` | Any | Issue tenant-scoped JWT |
| `GET /v1/me` | Authenticated | Inspect active tenant, user, and role |
| `POST /v1/admin/tenants` | Platform Admin | Onboard and manage tenants |
| `GET/POST/DELETE /v1/users` | Tenant Admin | Manage tenant team members |
| `GET/POST/DELETE /v1/api-keys` | Tenant Admin | Issue, list, revoke, and delete API keys |
| `GET/POST/DELETE /v1/documents` | Tenant Admin / Employee | Upload, list, poll jobs, and delete documents |
| `PUT /v1/documents/{id}/acl` | Tenant Admin | Update document ACLs and invalidate cache |
| `POST /v1/search` | Employee / Admin | ACL-enforced hybrid search |
| `POST /v1/ask` | Employee / Admin | Grounded RAG Q&A with SSE streaming & citations |
| `GET /v1/usage` | Tenant Admin | Aggregated token, cost, and latency analytics |

---

## Demo Limitations

- **Cold Starts:** Render Free web services spin down after 15 minutes of inactivity (~30–50s cold start on first request).
- **Inline Ingestion:** In free cloud mode (`ENABLE_INLINE_WORKER=true`), document ingestion runs asynchronously inside the FastAPI process rather than a separate worker container; large batch uploads should use `docker-compose.prod.yml`.
- **Groq Free Quota:** Rate-limited by Groq free-tier TPM/RPM; on provider errors or rate limits, the pipeline falls back to grounded extractive responses.
- **Public Registration:** Enterprise workspaces are tenant-isolated; new users are provisioned by a Tenant Admin (`POST /v1/users`) or seeded via `python -m app.db.seed`.

---

## Testing & Verification

```bash
# Full backend test suite
pytest -v

# Targeted security & cloud demo tests
pytest -v tests/security/ tests/test_cloud_demo_config.py

# Linting & formatting
ruff check .
black --check .

# Frontend lint & production build
cd frontend && npm run lint && npm run build
```
