"use client";

import React, { useEffect, useState } from "react";
import { BarChart3, Coins, Clock, MessageSquare, Cpu } from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import { ApiError, getUsageSummary } from "@/lib/api";
import type { UsageSummary } from "@/lib/types";

export default function UsagePage() {
  const { token } = useAuth();
  const [days, setDays] = useState(30);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    let active = true;

    async function load() {
      setLoading(true);
      setError(null);
      try {
        const res = await getUsageSummary(token!, days);
        if (active) setUsage(res);
      } catch (err) {
        if (active) {
          setError(
            err instanceof ApiError
              ? err.message
              : "Failed to load usage analytics."
          );
        }
      } finally {
        if (active) setLoading(false);
      }
    }

    load();
    return () => {
      active = false;
    };
  }, [token, days]);

  const totalTokens = usage
    ? usage.total_query_tokens + usage.total_answer_tokens
    : 0;
  const queryShare =
    totalTokens > 0 && usage
      ? Math.round((usage.total_query_tokens / totalTokens) * 100)
      : 50;

  return (
    <DashboardShell>
      <div className="space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-slate-900">
              Usage Analytics
            </h1>
            <p className="text-sm text-slate-500 mt-0.5">
              Tenant-scoped query volume, token consumption, latency, and cost
              tracking.
            </p>
          </div>

          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="px-3 py-2 text-sm rounded-lg border border-slate-300 bg-white text-slate-700 self-start"
          >
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
        </div>

        {error && (
          <div className="p-4 rounded-xl bg-red-50 border border-red-200 text-sm text-red-700">
            {error}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-xs font-medium text-slate-500 mb-2">
              <span>Total Queries</span>
              <MessageSquare className="w-4 h-4 text-indigo-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading ? "—" : usage?.total_queries.toLocaleString() ?? 0}
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-xs font-medium text-slate-500 mb-2">
              <span>Total Tokens</span>
              <Cpu className="w-4 h-4 text-emerald-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading ? "—" : totalTokens.toLocaleString()}
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-xs font-medium text-slate-500 mb-2">
              <span>Estimated Cost</span>
              <Coins className="w-4 h-4 text-amber-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading
                ? "—"
                : `$${(usage?.total_cost_usd ?? 0).toFixed(4)}`}
            </p>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
            <div className="flex items-center justify-between text-xs font-medium text-slate-500 mb-2">
              <span>Average Latency</span>
              <Clock className="w-4 h-4 text-blue-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900">
              {loading
                ? "—"
                : `${Math.round(usage?.avg_latency_ms ?? 0)} ms`}
            </p>
          </div>
        </div>

        {/* Token Distribution */}
        <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs space-y-4">
          <div className="flex items-center gap-2">
            <BarChart3 className="w-4 h-4 text-indigo-600" />
            <h2 className="text-base font-semibold text-slate-900">
              Token Distribution ({days} days)
            </h2>
          </div>

          {loading ? (
            <p className="text-sm text-slate-500">Loading breakdown...</p>
          ) : (
            <>
              <div className="h-4 w-full rounded-full bg-slate-100 overflow-hidden flex">
                <div
                  className="bg-indigo-600 h-full"
                  style={{ width: `${queryShare}%` }}
                />
                <div
                  className="bg-emerald-500 h-full"
                  style={{ width: `${100 - queryShare}%` }}
                />
              </div>
              <div className="flex flex-wrap items-center justify-between text-xs text-slate-600 gap-4">
                <span className="flex items-center gap-2">
                  <span className="w-3 h-3 rounded-sm bg-indigo-600 inline-block" />
                  Query / Context Tokens:{" "}
                  <strong className="text-slate-900">
                    {(usage?.total_query_tokens ?? 0).toLocaleString()}
                  </strong>
                </span>
                <span className="flex items-center gap-2">
                  <span className="w-3 h-3 rounded-sm bg-emerald-500 inline-block" />
                  Generated Answer Tokens:{" "}
                  <strong className="text-slate-900">
                    {(usage?.total_answer_tokens ?? 0).toLocaleString()}
                  </strong>
                </span>
              </div>
            </>
          )}
        </div>
      </div>
    </DashboardShell>
  );
}
