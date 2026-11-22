# Multi-Tenant Enterprise Knowledge Search (RAG) Platform

A production-grade, multi-tenant enterprise search and question-answering platform built for MedInsure Labs. Features strict tenant isolation with PostgreSQL Row-Level Security (RLS), permission-aware hybrid search (vector + BM25) with cross-encoder reranking, and citation-backed streaming answers for B2B healthcare and insurance compliance.

---

## Architecture & Security Highlights

- **Row-Level Security (RLS) & FORCE RLS:** Every tenant-scoped table enforces strict kernel-level PostgreSQL RLS policies with `FORCE ROW LEVEL SECURITY`.
- **Database Role Separation:**
  - `rag_user`: Schema owner for Alembic DDL migrations and administrative seeding (isolated from request handling).
  - `rag_app`: Application runtime user (`NOSUPERUSER`, `NOBYPASSRLS`) with DML access restricted by RLS; revoked from modifying the `tenants` table.
  - `rag_platform_admin`: Dedicated least-privilege role (`NOSUPERUSER`, `NOBYPASSRLS`) restricted solely to tenant lifecycle management.
- **Fail-Closed Access Control:** Zero-tenant-context queries return 0 rows. Documents without explicit ACLs are completely invisible to search and retrieval.
- **Transaction-Local Isolation:** Tenant context is set per transaction via `SELECT set_config('app.tenant_id', :tenant_id, true)`, preventing connection pool leakage.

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
