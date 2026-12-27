"""scripts/demo_e2e.py — End-to-end verification & demo script against a live API (T21)."""

from __future__ import annotations

import argparse
import json
import time

import httpx


def run_demo(base_url: str, email: str, password: str, tenant_id: str) -> None:
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0) as client:
        # 1. Health check
        r = client.get("/health")
        r.raise_for_status()
        print("[1] Health:", r.json())

        # 2. Authenticate
        r = client.post(
            "/v1/auth/token",
            json={"email": email, "password": password, "tenant_id": tenant_id},
        )
        r.raise_for_status()
        token = r.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        print("[2] Authenticated JWT acquired.")

        # 3. Upload sample document with tenant-wide ACL
        sample_md = (
            b"# Claims Settlement Policy\n\n"
            b"Standard health insurance claims are settled within 30 calendar days.\n"
        )
        r = client.post(
            "/v1/documents",
            headers=headers,
            files={"file": ("demo_policy.md", sample_md, "text/markdown")},
            data={
                "title": "Demo Claims Policy",
                "acl": json.dumps({"tenant_wide": True}),
            },
        )
        r.raise_for_status()
        upload_data = r.json()
        job_id = upload_data["job_id"]
        print("[3] Uploaded document:", upload_data["document_id"], "job:", job_id)

        # 4. Poll job status
        for _ in range(15):
            jr = client.get(f"/v1/documents/jobs/{job_id}", headers=headers)
            jr.raise_for_status()
            status = jr.json()["status"]
            if status in ("indexed", "failed"):
                print("[4] Ingestion status:", status)
                break
            time.sleep(1.0)

        # 5. Ask grounded question via /v1/ask (SSE)
        with client.stream(
            "POST",
            "/v1/ask",
            headers=headers,
            json={
                "question": "Within how many days are claims settled?",
                "stream": True,
            },
        ) as resp:
            resp.raise_for_status()
            print("[5] /v1/ask SSE stream:")
            for line in resp.iter_lines():
                if line:
                    print("   ", line)

        # 6. Check usage
        ur = client.get("/v1/usage", headers=headers)
        if ur.status_code == 200:
            print("[6] Tenant usage:", ur.json())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Multi-Tenant RAG E2E Demo")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--tenant-id", required=True)
    args = parser.parse_args()
    run_demo(args.url, args.email, args.password, args.tenant_id)
