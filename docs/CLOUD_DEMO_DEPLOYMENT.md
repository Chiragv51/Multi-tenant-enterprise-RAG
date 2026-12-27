# Free Cloud Demo Deployment Guide (₹0 Tier)

This guide deploys a live recruiter-ready demo of **AegisRAG** at **₹0/month** without modifying the enterprise Docker deployment (`docker-compose.yml` and `docker-compose.prod.yml`).

## Architecture Overview

| Component | Free Cloud Service | Enterprise Docker Equivalent |
| --- | --- | --- |
| **Frontend** | Vercel Hobby (`frontend/`) | Local / CDN |
| **API + Inline Worker** | Render Free Web Service (`render.yaml`) | FastAPI + Dedicated Worker |
| **PostgreSQL + pgvector** | Supabase Free (`pgvector` + RLS) | `rag_postgres` |
| **Object Storage** | Supabase S3-Compatible Storage | `rag_minio` |
| **Redis (Cache & Rate Limit)** | Upstash Free (`rediss://` TLS) | `rag_redis` |
| **LLM** | Groq Free API (`openai/gpt-oss-120b`) | Groq API |

> **Note:** On Render's free web service, `ENABLE_INLINE_WORKER=true` runs document ingestion asynchronously inside the FastAPI process (`asyncio.create_task`), eliminating the need for a paid background worker service while preserving tenant isolation, RLS, and document ACLs.

---

## Step 1: Supabase (PostgreSQL + pgvector + S3 Storage)

1. Create a free project on [Supabase](https://supabase.com).
2. Open **SQL Editor** and run `infra/supabase/setup_demo_roles.sql` (replace the placeholder passwords for `rag_demo_app` and `rag_demo_platform_admin`).
3. Copy your **Session Pooler** (port `5432`) PostgreSQL connection string from **Project Settings -> Database**, substituting `rag_demo_app.<project-ref>` and `rag_demo_platform_admin.<project-ref>` for `APP_DATABASE_URL` and `PLATFORM_DATABASE_URL` with `?sslmode=require` (and `?ssl=require` for `DATABASE_URL` when running `alembic upgrade head`).
4. Open **Storage** -> **Create bucket** named `tenant-documents` (Private).
5. Go to **Project Settings -> Storage -> S3 Connection** and generate an S3 Access Key ID and Secret Access Key. Note the S3 Endpoint URL (`https://<project-ref>.supabase.co/storage/v1/s3`) and Region.

## Step 2: Upstash Redis (Free Tier)

1. Create a free Redis database on [Upstash](https://upstash.com).
2. Copy the `rediss://default:<token>@<host>:6379` TLS connection string as `REDIS_URL`.
3. Keep `REDIS_REQUIRED=false` in demo mode so `/health/ready` remains healthy even if the free Redis instance is idle-paused, or set `REDIS_REQUIRED=true` for strict readiness.

## Step 3: Render (FastAPI Backend)

1. Push your repository to GitHub.
2. In [Render](https://render.com), click **New + -> Blueprint** and select this repository (`render.yaml` is auto-detected).
3. Fill in the `sync: false` environment variables (see `.env.demo.example`):
   - `DATABASE_URL`, `APP_DATABASE_URL`, `PLATFORM_DATABASE_URL`
   - `REDIS_URL`
   - `S3_ENDPOINT_URL`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`
   - `GROQ_API_KEY`
   - `CORS_ORIGINS` (update with your Vercel URL after Step 4)
4. Deploy. `render.yaml` automatically runs `alembic upgrade head` and starts `uvicorn app.main:app`.
5. Immediately after `alembic upgrade head` completes, open Supabase **SQL Editor** and run `infra/supabase/post_migration_grants.sql` to lock down least-privilege grants across all migrated tables.
6. Seed demo tenants/users via Render Shell (or locally pointing `DATABASE_URL` to Supabase):
   ```bash
   python -m app.db.seed
   ```

## Step 4: Vercel (Next.js Frontend)

1. In [Vercel](https://vercel.com), import the GitHub repository.
2. Set **Root Directory** to `frontend` (uses `frontend/vercel.json`).
3. Add environment variable:
   - `NEXT_PUBLIC_API_URL=https://<your-render-service>.onrender.com`
4. Deploy.
5. Copy the resulting `https://<your-app>.vercel.app` URL into Render's `CORS_ORIGINS` environment variable and redeploy Render if needed.

## Free-Tier Notes

- Render Free services spin down after 15 minutes of inactivity; the first request after idle takes ~30–50 seconds to cold-start.
- `DB_POOL_SIZE=5` and `DB_MAX_OVERFLOW=5` keep connection usage safely within Supabase Free pool limits.
