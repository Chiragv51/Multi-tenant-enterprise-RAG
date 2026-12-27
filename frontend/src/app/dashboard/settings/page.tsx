"use client";

import React from "react";
import { useRouter } from "next/navigation";
import { LogOut, ShieldCheck, Server } from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import { API_BASE_URL } from "@/lib/api";

export default function SettingsPage() {
  const { user, tenantHint, logout } = useAuth();
  const router = useRouter();

  const handleLogout = () => {
    logout();
    router.replace("/login");
  };

  return (
    <DashboardShell>
      <div className="space-y-6 max-w-3xl">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Settings</h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Active tenant session details, API endpoint configuration, and
            authentication controls.
          </p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs space-y-4">
          <div className="flex items-center gap-2 text-slate-900 font-semibold text-base">
            <ShieldCheck className="w-4 h-4 text-indigo-600" />
            Tenant Session Context
          </div>
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
            <div>
              <dt className="text-xs text-slate-500">Tenant Name / Hint</dt>
              <dd className="font-medium text-slate-900 mt-0.5">
                {tenantHint || "—"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Tenant ID</dt>
              <dd className="font-mono text-xs text-slate-800 mt-0.5 break-all">
                {user?.tenant_id}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">User ID</dt>
              <dd className="font-mono text-xs text-slate-800 mt-0.5 break-all">
                {user?.user_id}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">RBAC Role</dt>
              <dd className="font-medium text-indigo-700 mt-0.5">
                {user?.role}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Principal Type</dt>
              <dd className="text-slate-800 mt-0.5">{user?.principal_type}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Groups</dt>
              <dd className="text-slate-800 mt-0.5">
                {user?.groups?.length ? user.groups.join(", ") : "None"}
              </dd>
            </div>
          </dl>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs space-y-3">
          <div className="flex items-center gap-2 text-slate-900 font-semibold text-base">
            <Server className="w-4 h-4 text-slate-600" />
            Backend Configuration
          </div>
          <p className="text-xs text-slate-500">
            Configured via <code className="font-mono">NEXT_PUBLIC_API_URL</code>
            :
          </p>
          <div className="p-3 rounded-lg bg-slate-50 border border-slate-200 font-mono text-xs text-slate-800">
            {API_BASE_URL}
          </div>
        </div>

        <div className="bg-white rounded-xl border border-red-200 p-6 shadow-xs flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Sign Out</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Clear your local JWT session and return to the login screen.
            </p>
          </div>
          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 text-white text-sm font-semibold cursor-pointer"
          >
            <LogOut className="w-4 h-4" />
            Sign Out
          </button>
        </div>
      </div>
    </DashboardShell>
  );
}
