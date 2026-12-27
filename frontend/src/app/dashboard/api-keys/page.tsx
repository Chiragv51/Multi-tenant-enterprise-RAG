"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  KeyRound,
  Plus,
  Copy,
  Check,
  Ban,
  Trash2,
  AlertCircle,
} from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import {
  ApiError,
  createApiKey,
  deleteApiKey,
  listApiKeys,
  revokeApiKey,
} from "@/lib/api";
import type { ApiKeyItem } from "@/lib/types";

export default function ApiKeysPage() {
  const { token } = useAuth();
  const [keys, setKeys] = useState<ApiKeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [newRawKey, setNewRawKey] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const loadKeys = useCallback(async () => {
    if (!token) return;
    try {
      const res = await listApiKeys(token);
      setKeys(res);
      setError(null);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to load API keys."
      );
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    listApiKeys(token)
      .then((res) => {
        if (!active) return;
        setKeys(res);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(
          err instanceof ApiError ? err.message : "Failed to load API keys."
        );
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !name.trim()) return;
    setCreating(true);
    setError(null);
    try {
      const res = await createApiKey(token, name.trim());
      setNewRawKey(res.api_key);
      setName("");
      await loadKeys();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to create API key."
      );
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (id: string) => {
    if (!token) return;
    setError(null);
    try {
      await revokeApiKey(token, id);
      await loadKeys();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to revoke API key."
      );
    }
  };

  const handleDelete = async (id: string) => {
    if (!token) return;
    setError(null);
    try {
      await deleteApiKey(token, id);
      setKeys((prev) => prev.filter((k) => k.id !== id));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to delete API key."
      );
    }
  };

  const copySecret = async () => {
    if (!newRawKey) return;
    await navigator.clipboard.writeText(newRawKey);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <DashboardShell>
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">API Keys</h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Issue and revoke tenant-scoped API keys for programmatic access via{" "}
            <code className="font-mono text-xs bg-slate-100 px-1.5 py-0.5 rounded">
              X-API-Key
            </code>
            .
          </p>
        </div>

        {error && (
          <div className="p-4 rounded-xl bg-red-50 border border-red-200 flex items-start gap-2.5 text-sm text-red-700">
            <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {newRawKey && (
          <div className="p-5 rounded-xl bg-emerald-50 border border-emerald-200 space-y-2">
            <p className="text-sm font-semibold text-emerald-900">
              New API Key Created — Copy it now (shown only once)
            </p>
            <div className="flex items-center gap-2">
              <code className="flex-1 p-2.5 rounded-lg bg-white border border-emerald-300 font-mono text-xs text-slate-900 break-all">
                {newRawKey}
              </code>
              <button
                type="button"
                onClick={copySecret}
                className="px-3 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
              >
                {copied ? (
                  <>
                    <Check className="w-3.5 h-3.5" /> Copied
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5" /> Copy
                  </>
                )}
              </button>
            </div>
          </div>
        )}

        {/* Create Key Form */}
        <form
          onSubmit={handleCreate}
          className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs flex flex-col sm:flex-row gap-3"
        >
          <input
            type="text"
            required
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Key label (e.g. ci-pipeline or production-app)"
            className="flex-1 px-3 py-2 text-sm rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500"
          />
          <button
            type="submit"
            disabled={creating}
            className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-semibold cursor-pointer"
          >
            <Plus className="w-4 h-4" />
            {creating ? "Generating..." : "Create API Key"}
          </button>
        </form>

        {/* Keys Table */}
        <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          {loading ? (
            <div className="p-10 text-center text-sm text-slate-500">
              Loading API keys...
            </div>
          ) : keys.length === 0 ? (
            <div className="p-10 text-center">
              <KeyRound className="w-8 h-8 text-slate-300 mx-auto mb-2" />
              <p className="text-sm text-slate-600">
                No API keys created yet.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-xs font-semibold text-slate-600 uppercase">
                    <th className="py-3 px-4">Name</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4">Created</th>
                    <th className="py-3 px-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-sm">
                  {keys.map((k) => (
                    <tr key={k.id} className="hover:bg-slate-50/70">
                      <td className="py-3.5 px-4">
                        <p className="font-medium text-slate-900">{k.name}</p>
                        <p className="text-xs font-mono text-slate-400">
                          {k.id}
                        </p>
                      </td>
                      <td className="py-3.5 px-4">
                        <span
                          className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-medium ${
                            k.is_active
                              ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                              : "bg-slate-100 text-slate-600 border border-slate-200"
                          }`}
                        >
                          {k.is_active ? "Active" : "Revoked"}
                        </span>
                      </td>
                      <td className="py-3.5 px-4 text-xs text-slate-500">
                        {new Date(k.created_at).toLocaleString()}
                      </td>
                      <td className="py-3.5 px-4 text-right space-x-2">
                        {k.is_active && (
                          <button
                            type="button"
                            onClick={() => handleRevoke(k.id)}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-amber-700 hover:bg-amber-50 cursor-pointer"
                          >
                            <Ban className="w-3.5 h-3.5" />
                            Revoke
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => handleDelete(k.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-red-600 hover:bg-red-50 cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                          Delete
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
