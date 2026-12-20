# Multi-Tenant Enterprise Knowledge Search (RAG) Platform

A production-grade, multi-tenant enterprise search and question-answering platform built for MedInsure Labs. Features strict tenant isolation with PostgreSQL Row-Level Security (RLS), permission-aware hybrid search (vector + BM25) with cross-encoder reranking, and citation-backed streaming answers for B2B healthcare and insurance compliance.

---

## Architecture & Security Highlights

```mermaid
flowchart LR
    C[Client] --> API[FastAPI + Auth + Rate Limit + Correlation ID]
    API -->|/v1/ask| Cache[Redis Tenant-Isolated Query Cache]
    Cache -->|Miss| Ret[Hybrid Retrieval: pgvector + tsvector RRF + Reranker]
    Ret -->|ACL EXISTS + RLS| PG[(PostgreSQL 16 + pgvector)]
    Ret --> LLM[Prompt Builder + Injection Defense + LLM SSE]
    API -->|/v1/documents| MinIO[(MinIO Object Storage)]
    API --> Q[Redis Queue] --> W[Ingestion Worker] --> PG
    API --> Prom[Prometheus /metrics + JSON Logs]
```

- **Row-Level Security (RLS) & FORCE RLS:** Every tenant-scoped table enforces strict kernel-level PostgreSQL RLS policies with `FORCE ROW LEVEL SECURITY`.
- **Database Role Separation:**
  - `rag_user`: Schema owner for Alembic DDL migrations and administrative seeding (isolated from request handling).
  - `rag_app`: Application runtime user (`NOSUPERUSER`, `NOBYPASSRLS`) with DML access restricted by RLS; revoked from modifying the `tenants` table.
  - `rag_platform_admin`: Dedicated least-privilege role (`NOSUPERUSER`, `NOBYPASSRLS`) restricted solely to tenant lifecycle management.
- **Fail-Closed Access Control:** Zero-tenant-context queries return 0 rows. Documents without explicit ACLs are completely invisible to search and retrieval.
- **Transaction-Local Isolation:** Tenant context is set per transaction via `SELECT set_config('app.tenant_id', :tenant_id, true)`, preventing connection pool leakage.
- **Tenant-Isolated Cache & Rate Limiting:** Redis query cache keys include `tenant_id`, `user_id`, and a per-tenant invalidation epoch; token-bucket rate limiting enforces per-tenant and per-user quotas.

---

## Prerequisites

- **Python:** 3.11+ (Python 3.11, 3.12, or 3.13)
- **Docker & Docker Compose:** Docker Desktop or Docker Engine with Compose V2
- **Git**

---

## Local Setup Guide

### 1. Environment Configuration

Clone the repository and copy the environment template:
```bash
cp .env.example .env
```

Review `.env` to verify development database credentials and ports. For local development on host, PostgreSQL is forwarded to port `5433`:
```env
POSTGRES_USER=rag_user
POSTGRES_PASSWORD=rag_secure_password
POSTGRES_DB=rag_enterprise_db
POSTGRES_PORT=5433
POSTGRES_HOST=localhost

DATABASE_URL=postgresql+asyncpg://rag_user:rag_secure_password@localhost:5433/rag_enterprise_db
POSTGRES_APP_USER=rag_app
POSTGRES_APP_PASSWORD=rag_app_password
APP_DATABASE_URL=postgresql+asyncpg://rag_app:rag_app_password@localhost:5433/rag_enterprise_db
POSTGRES_PLATFORM_USER=rag_platform_admin
POSTGRES_PLATFORM_PASSWORD=rag_platform_password
PLATFORM_DATABASE_URL=postgresql+asyncpg://rag_platform_admin:rag_platform_password@localhost:5433/rag_enterprise_db
```

### 2. Install Dependencies

Create and activate a virtual environment, then install requirements in editable mode with development dependencies:
```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows:
.venv\Scripts\activate

python -m pip install --upgrade pip
pip install -e ".[dev]"
```

### 3. Start Infrastructure Services

Spin up PostgreSQL (with pgvector), Redis, and MinIO:
```bash
docker compose up -d
```

Verify all containers are healthy:
```bash
docker compose ps
```

### 4. Apply Database Migrations

Apply Alembic schema migrations as the schema owner (`rag_user`):
```bash
alembic upgrade head
```

### 5. Provision Least-Privilege Database Roles

Create runtime roles (`rag_app`, `rag_platform_admin`), grant schema permissions, enforce `NOBYPASSRLS`, and configure passwords:
```bash
python infra/postgres/apply_roles.py
```

### 6. Seed Development Data

Seed sample tenants (`CityCare`, `SecureLife`, `TechNova`), users, groups, and documents:
```bash
python -m app.db.seed
```

---

## Application Startup

Run the FastAPI application with Uvicorn:
```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- **Interactive API Documentation (Swagger):** `http://localhost:8000/docs`
- **Alternative Documentation (ReDoc):** `http://localhost:8000/redoc`
- **Health Check Endpoint:** `http://localhost:8000/health`
- **Prometheus Metrics Endpoint:** `http://localhost:8000/metrics`

Start the background ingestion worker:
```bash
python -m app.ingestion.worker
```

### Key API Endpoints (`/v1`)

| Endpoint | Role | Purpose |
| --- | --- | --- |
| `POST /v1/auth/token` | Any | Issue tenant-scoped JWT |
| `POST /v1/admin/tenants` | Platform Admin | Onboard / manage tenants |
| `POST /v1/users`, `POST /v1/users/groups` | Tenant Admin | Manage tenant users and groups |
| `POST /v1/documents`, `PUT /v1/documents/{id}`, `DELETE /v1/documents/{id}` | Tenant Admin | Upload, version, and delete documents with ACLs |
| `PUT /v1/documents/{id}/acl` | Tenant Admin | Update document ACLs (invalidates tenant cache) |
| `POST /v1/search` | Employee / Admin | ACL-enforced vector, full-text, or hybrid + reranked search |
| `POST /v1/ask` | Employee / Admin | Grounded RAG Q&A with citations, abstention, and SSE streaming |
| `GET /v1/usage` | Tenant Admin | Aggregated token, cost, and latency metrics |

### Evaluation, Benchmark & Demo

```bash
# Run 210-doc / 60-question RAG ablation study (outputs eval/ablation_results.json)
python -m eval.run_eval

# Run async concurrency benchmark
python -m tests.load.benchmark_rag --concurrency 20 --requests 100

# Run end-to-end demo against live API
python -m scripts.demo_e2e --url http://localhost:8000 --email <email> --password <pw> --tenant-id <uuid>
```

---

## Testing & Quality Assurance

### Run Full Test Suite
```bash
pytest -v
```

### Run Dedicated Security Test Suite
```bash
pytest -v tests/security/
```

### Run Code Formatting & Linting Checks
```bash
ruff check .
black --check .
```

---

## Troubleshooting

- **`FATAL: role "rag_app" does not exist` or `password authentication failed`:**
  Run `python infra/postgres/apply_roles.py` to recreate the roles and sync passwords defined in your `.env`.
- **`Connection refused` on port 5433:**
  Check if `rag_postgres` container is running via `docker compose ps`. Note that host machines map to port `5433`, while inside Docker networks it connects on `5432`.
- **`Zero rows returned` unexpectedly during manual queries:**
  Queries executed under `rag_app` enforce Row-Level Security. You must execute `SELECT set_config('app.tenant_id', '<tenant_uuid>', true);` within an active transaction block before querying tenant tables.
- **Database reset:**
  To wipe and recreate local database volumes:
  ```bash
  docker compose down -v
  docker compose up -d
  alembic upgrade head
  python infra/postgres/apply_roles.py
  python -m app.db.seed
  ```
