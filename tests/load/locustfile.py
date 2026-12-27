"""tests/load/locustfile.py — Locust load test script for live RAG API (T19)."""

from __future__ import annotations

import os

from locust import HttpUser, between, task


class RAGEmployeeUser(HttpUser):
    wait_time = between(0.5, 2.0)

    def on_start(self) -> None:
        self.token = os.getenv("RAG_TEST_JWT", "")
        self.headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}

    @task(1)
    def health_check(self) -> None:
        self.client.get("/health")

    @task(4)
    def ask_question(self) -> None:
        if not self.token:
            return
        self.client.post(
            "/v1/ask",
            headers=self.headers,
            json={
                "question": "What is the claim settlement timeline?",
                "stream": False,
            },
        )
