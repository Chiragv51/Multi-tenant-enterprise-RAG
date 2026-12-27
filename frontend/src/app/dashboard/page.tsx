"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  FileText,
  MessageSquareText,
  Activity,
  Clock,
  CheckCircle2,
  AlertTriangle,
  ArrowUpRight,
  Upload,
} from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import {
  ApiError,
  getHealthReady,
  getUsageSummary,
  listDocuments,
} from "@/lib/api";
import type { DocumentItem, HealthResponse, UsageSummary } from "@/lib/types";

export default function DashboardOverviewPage() {
  const { token, user } = useAuth();
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    let active = true;

    async function load() {
      setLoading(true);
      setError(null);
      try {
        const [docsRes, usageRes, healthRes] = await Promise.all([
          listDocuments(token!),
          getUsageSummary(token!, 30).catch(() => null),
          getHealthReady().catch(() => null),
        ]);
        if (!active) return;
        setDocs(docsRes);
        setUsage(usageRes);
        setHealth(healthRes);
      } catch (err) {
        if (!active) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "Failed to load workspace overview."
        );
      } finally {
        if (active) setLoading(false);
      }
    }

    load();
    return () => {
      active = false;
    };
  }, [token]);

  const indexedCount = docs.filter((d) => d.status === "indexed").length;

  return (
    <DashboardShell>
      <div className="space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-slate-900">
              Workspace Overview
            </h1>
            <p className="text-sm text-slate-500 mt-0.5">
              Real-time status for tenant{" "}
              <span className="font-mono text-slate-700">
                {user?.tenant_id}
              </span>
            </p>
          </div>
          <div className="flex items-center gap-3">
            <Link
              href="/dashboard/documents"
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-sm font-medium text-slate-700 transition"
            >
              <Upload className="w-4 h-4" />
              Upload Document
            </Link>
            <Link
              href="/dashboard/chat"
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-sm font-semibold text-white transition"
            >
              <MessageSquareText className="w-4 h-4" />
              Ask AI
            </Link>
          </div>
        </div>

        {error && (
          <div className="p-4 rounded-xl bg-red-50 border border-red-200 text-sm text-red-700">
            {error}
          </div>
        )}

        {/* Metric Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-slate-500 text-xs font-medium mb-2">
              <span>Indexed Documents</span>
              <FileText className="w-4 h-4 text-indigo-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading ? "—" : `${indexedCount} / ${docs.length}`}
            </p>
            <p className="text-xs text-slate-500 mt-1">
              Ready for hybrid retrieval
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-slate-500 text-xs font-medium mb-2">
              <span>Queries (30d)</span>
              <MessageSquareText className="w-4 h-4 text-emerald-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading ? "—" : usage ? usage.total_queries : "N/A"}
            </p>
            <p className="text-xs text-slate-500 mt-1">
              {usage
                ? `${(usage.total_query_tokens + usage.total_answer_tokens).toLocaleString()} total tokens`
                : "Usage metrics"}
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-slate-500 text-xs font-medium mb-2">
              <span>Avg Latency (30d)</span>
              <Clock className="w-4 h-4 text-amber-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading
                ? "—"
                : usage
                  ? `${Math.round(usage.avg_latency_ms)} ms`
                  : "N/A"}
            </p>
            <p className="text-xs text-slate-500 mt-1">
              End-to-end RAG response
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-slate-500 text-xs font-medium mb-2">
              <span>Backend Readiness</span>
              <Activity className="w-4 h-4 text-blue-600" />
            </div>
            <div className="flex items-center gap-2 mt-1">
              {health?.status === "ready" || health?.status === "ok" ? (
                <>
                  <CheckCircle2 className="w-5 h-5 text-emerald-600" />
                  <span className="text-lg font-bold text-emerald-700 capitalize">
                    {health.status}
                  </span>
                </>
              ) : (
                <>
                  <AlertTriangle className="w-5 h-5 text-amber-500" />
                  <span className="text-lg font-bold text-slate-700">
                    {loading ? "Checking..." : health?.status || "Unknown"}
                  </span>
                </>
              )}
            </div>
            <p className="text-xs text-slate-500 mt-1">
              PostgreSQL, Redis &amp; MinIO
            </p>
          </div>
        </div>

        {/* Recent Documents */}
        <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          <div className="px-6 py-4 border-b border-slate-200 flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-900">
              Recent Knowledge Documents
            </h2>
            <Link
              href="/dashboard/documents"
              className="text-xs font-semibold text-indigo-600 hover:text-indigo-700 inline-flex items-center gap-1"
            >
              Manage all
              <ArrowUpRight className="w-3.5 h-3.5" />
            </Link>
          </div>

          {loading ? (
            <div className="p-8 text-center text-sm text-slate-500">
              Loading documents...
            </div>
          ) : docs.length === 0 ? (
            <div className="p-10 text-center">
              <FileText className="w-8 h-8 text-slate-300 mx-auto mb-2" />
              <p className="text-sm font-medium text-slate-700">
                No documents uploaded yet
              </p>
              <p className="text-xs text-slate-500 mt-1 mb-4">
                Upload PDF, DOCX, Markdown, or HTML files to start asking
                grounded questions.
              </p>
              <Link
                href="/dashboard/documents"
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 text-white text-xs font-semibold hover:bg-indigo-700"
              >
                Upload your first document
              </Link>
            </div>
          ) : (
            <div className="divide-y divide-slate-100">
              {docs.slice(0, 5).map((doc) => (
                <div
                  key={doc.id}
                  className="px-6 py-3.5 flex items-center justify-between gap-4 hover:bg-slate-50/60"
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-slate-900 truncate">
                      {doc.title}
                    </p>
                    <p className="text-xs text-slate-500 mt-0.5">
                      v{doc.version} &middot; {doc.acl_visibility} &middot;{" "}
                      {new Date(doc.created_at).toLocaleDateString()}
                    </p>
                  </div>
                  <span
                    className={`px-2.5 py-1 rounded-full text-xs font-medium capitalize shrink-0 ${
                      doc.status === "indexed"
                        ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                        : doc.status === "failed"
                          ? "bg-red-50 text-red-700 border border-red-200"
                          : "bg-amber-50 text-amber-700 border border-amber-200"
                    }`}
                  >
                    {doc.status}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </DashboardShell>
  );
}
