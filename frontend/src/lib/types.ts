export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface MeResponse {
  tenant_id: string;
  user_id: string;
  role: string;
  groups: string[];
  principal_type: string;
  api_key_id: string | null;
}

export interface HealthResponse {
  status: string;
  checks?: Record<string, string>;
}

export interface DocumentItem {
  id: string;
  tenant_id: string;
  title: string;
  status: string;
  version: number;
  file_size: number | null;
  mime_type: string | null;
  created_at: string;
  updated_at: string | null;
  acl_type: string;
  acl_visibility: string;
  user_count: number;
  group_count: number;
  acl_user_count: number;
  acl_group_count: number;
  needs_attention: boolean;
  document_id?: string | null;
  message?: string | null;
}

export interface DocumentUploadResponse {
  document_id: string;
  job_id: string | null;
  title: string;
  version: number;
  status: string;
  message: string;
}

export interface JobStatusResponse {
  id: string;
  tenant_id: string;
  document_id: string;
  status: string;
  progress: number;
  attempts: number;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface CitationItem {
  document_id: string;
  title: string;
  page?: number | null;
  chunk_id?: string;
}

export interface AskDonePayload {
  request_id?: string;
  latency_ms?: number;
  tokens?: { in: number; out: number };
  cached?: boolean;
  answer?: string | null;
  reason?: string;
}

export interface UserItem {
  id: string;
  tenant_id: string;
  email: string;
  role: string;
  created_at: string;
}

export interface ApiKeyItem {
  id: string;
  name: string;
  created_at: string;
  revoked_at: string | null;
  is_active: boolean;
}

export interface CreateApiKeyResponse {
  id: string;
  name: string;
  api_key: string;
  created_at: string;
}

export interface UsageSummary {
  tenant_id: string;
  days: number;
  total_queries: number;
  total_query_tokens: number;
  total_answer_tokens: number;
  total_cost_usd: number;
  avg_latency_ms: number;
}
