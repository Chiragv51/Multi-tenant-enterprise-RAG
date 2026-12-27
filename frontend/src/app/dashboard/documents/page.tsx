"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Upload,
  Trash2,
  FileText,
  RefreshCw,
  AlertCircle,
  CheckCircle2,
  Loader2,
  Shield,
} from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import {
  ApiError,
  deleteDocument,
  getJobStatus,
  listDocuments,
  uploadDocument,
} from "@/lib/api";
import type { DocumentItem, JobStatusResponse } from "@/lib/types";

function formatBytes(bytes: number | null) {
  if (!bytes) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function DocumentsPage() {
  const { token } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [visibility, setVisibility] = useState<"tenant_wide" | "restricted">(
    "tenant_wide"
  );
  const [uploading, setUploading] = useState(false);
  const [activeJob, setActiveJob] = useState<JobStatusResponse | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const fetchDocs = useCallback(async () => {
    if (!token) return;
    try {
      const data = await listDocuments(token);
      setDocs(data);
      setError(null);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to load documents."
      );
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    listDocuments(token)
      .then((data) => {
        if (!active) return;
        setDocs(data);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(
          err instanceof ApiError ? err.message : "Failed to load documents."
        );
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token]);

  // Poll active ingestion job
  useEffect(() => {
    if (!token || !activeJob) return;
    if (
      activeJob.status === "succeeded" ||
      activeJob.status === "completed" ||
      activeJob.status === "failed"
    ) {
      return;
    }

    const timer = setInterval(async () => {
      try {
        const job = await getJobStatus(token, activeJob.id);
        setActiveJob(job);
        if (
          job.status === "succeeded" ||
          job.status === "completed" ||
          job.status === "failed"
        ) {
          fetchDocs();
        }
      } catch {
        clearInterval(timer);
      }
    }, 1500);

    return () => clearInterval(timer);
  }, [token, activeJob, fetchDocs]);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !selectedFile) return;

    setUploading(true);
    setError(null);
    try {
      const aclJson =
        visibility === "tenant_wide"
          ? JSON.stringify({ tenant_wide: true })
          : JSON.stringify({ tenant_wide: false });
      const res = await uploadDocument(
        token,
        selectedFile,
        title || selectedFile.name,
        aclJson
      );
      setSelectedFile(null);
      setTitle("");
      if (fileInputRef.current) fileInputRef.current.value = "";

      if (res.job_id) {
        const job = await getJobStatus(token, res.job_id);
        setActiveJob(job);
      }
      await fetchDocs();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to upload document."
      );
    } finally {
      setUploading(false);
    }
  };

  const handleDelete = async (docId: string) => {
    if (!token) return;
    setDeletingId(docId);
    setError(null);
    try {
      await deleteDocument(token, docId);
      setDocs((prev) => prev.filter((d) => d.id !== docId));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to delete document."
      );
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <DashboardShell>
      <div className="space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-slate-900">Documents</h1>
            <p className="text-sm text-slate-500 mt-0.5">
              Upload PDF, DOCX, Markdown, TXT, or HTML files into your
              tenant-isolated vector index.
            </p>
          </div>
          <button
            type="button"
            onClick={fetchDocs}
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-xs font-semibold text-slate-700 cursor-pointer self-start"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>

        {error && (
          <div className="p-4 rounded-xl bg-red-50 border border-red-200 flex items-start gap-2.5 text-sm text-red-700">
            <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* Upload Card */}
        <form
          onSubmit={handleUpload}
          className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs space-y-4"
        >
          <h2 className="text-base font-semibold text-slate-900">
            Upload &amp; Index Document
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                File (.pdf, .docx, .md, .txt, .html)
              </label>
              <input
                ref={fileInputRef}
                type="file"
                required
                accept=".pdf,.docx,.md,.markdown,.txt,.html,.htm"
                onChange={(e) => {
                  const f = e.target.files?.[0] || null;
                  setSelectedFile(f);
                  if (f && !title) setTitle(f.name);
                }}
                className="block w-full text-xs text-slate-600 file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border-0 file:text-xs file:font-semibold file:bg-indigo-50 file:text-indigo-700 hover:file:bg-indigo-100 cursor-pointer"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                Document Title
              </label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Optional custom title"
                className="w-full px-3 py-2 text-sm rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                Access Control (ACL)
              </label>
              <select
                value={visibility}
                onChange={(e) =>
                  setVisibility(
                    e.target.value as "tenant_wide" | "restricted"
                  )
                }
                className="w-full px-3 py-2 text-sm rounded-lg border border-slate-300 bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
              >
                <option value="tenant_wide">Tenant-wide (All members)</option>
                <option value="restricted">Restricted (Owner / ACL)</option>
              </select>
            </div>
          </div>

          <div className="flex items-center justify-between pt-2">
            <p className="text-xs text-slate-500">
              Files are stored in MinIO and chunked asynchronously by the
              ingestion worker.
            </p>
            <button
              type="submit"
              disabled={uploading || !selectedFile}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-semibold transition cursor-pointer"
            >
              {uploading ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Upload className="w-4 h-4" />
              )}
              {uploading ? "Uploading..." : "Upload Document"}
            </button>
          </div>
        </form>

        {/* Active Job Banner */}
        {activeJob && (
          <div
            className={`p-4 rounded-xl border flex items-center justify-between gap-4 ${
              activeJob.status === "succeeded" ||
              activeJob.status === "completed"
                ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                : activeJob.status === "failed"
                  ? "bg-red-50 border-red-200 text-red-800"
                  : "bg-indigo-50 border-indigo-200 text-indigo-800"
            }`}
          >
            <div className="flex items-center gap-3">
              {activeJob.status === "succeeded" ||
              activeJob.status === "completed" ? (
                <CheckCircle2 className="w-5 h-5 shrink-0" />
              ) : activeJob.status === "failed" ? (
                <AlertCircle className="w-5 h-5 shrink-0" />
              ) : (
                <Loader2 className="w-5 h-5 animate-spin shrink-0" />
              )}
              <div className="text-sm">
                <p className="font-semibold">
                  Ingestion job {activeJob.status} ({activeJob.progress}%)
                </p>
                <p className="text-xs opacity-80 font-mono">
                  Job ID: {activeJob.id}
                  {activeJob.error ? ` — ${activeJob.error}` : ""}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setActiveJob(null)}
              className="text-xs font-semibold underline cursor-pointer"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Documents Table */}
        <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          {loading ? (
            <div className="p-10 text-center text-sm text-slate-500">
              Loading tenant documents...
            </div>
          ) : docs.length === 0 ? (
            <div className="p-12 text-center">
              <FileText className="w-9 h-9 text-slate-300 mx-auto mb-2" />
              <p className="text-sm font-medium text-slate-700">
                No documents in this tenant
              </p>
              <p className="text-xs text-slate-500 mt-1">
                Upload a document above to begin indexing.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-xs font-semibold text-slate-600 uppercase tracking-wider">
                    <th className="py-3 px-4">Title</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4">ACL</th>
                    <th className="py-3 px-4">Size</th>
                    <th className="py-3 px-4">Version</th>
                    <th className="py-3 px-4">Created</th>
                    <th className="py-3 px-4 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-sm">
                  {docs.map((doc) => (
                    <tr key={doc.id} className="hover:bg-slate-50/70">
                      <td className="py-3.5 px-4">
                        <p className="font-medium text-slate-900">
                          {doc.title}
                        </p>
                        <p className="text-xs text-slate-400 font-mono">
                          {doc.id}
                        </p>
                      </td>
                      <td className="py-3.5 px-4">
                        <span
                          className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-medium capitalize ${
                            doc.status === "indexed"
                              ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                              : doc.status === "failed"
                                ? "bg-red-50 text-red-700 border border-red-200"
                                : "bg-amber-50 text-amber-700 border border-amber-200"
                          }`}
                        >
                          {doc.status}
                        </span>
                      </td>
                      <td className="py-3.5 px-4">
                        <span className="inline-flex items-center gap-1 text-xs text-slate-600">
                          <Shield className="w-3.5 h-3.5 text-slate-400" />
                          {doc.acl_visibility}
                        </span>
                      </td>
                      <td className="py-3.5 px-4 text-slate-600 text-xs">
                        {formatBytes(doc.file_size)}
                      </td>
                      <td className="py-3.5 px-4 text-slate-600 text-xs">
                        v{doc.version}
                      </td>
                      <td className="py-3.5 px-4 text-slate-500 text-xs">
                        {new Date(doc.created_at).toLocaleString()}
                      </td>
                      <td className="py-3.5 px-4 text-right">
                        <button
                          type="button"
                          disabled={deletingId === doc.id}
                          onClick={() => handleDelete(doc.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-red-600 hover:bg-red-50 disabled:opacity-50 cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                          {deletingId === doc.id ? "Deleting..." : "Delete"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </DashboardShell>
  );
}
