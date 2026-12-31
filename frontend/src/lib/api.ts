import type {
  ApiKeyItem,
  AskDonePayload,
  CitationItem,
  CreateApiKeyResponse,
  DocumentItem,
  DocumentUploadResponse,
  HealthResponse,
  JobStatusResponse,
  MeResponse,
  TokenResponse,
  UsageSummary,
  UserItem,
} from "./types";

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseError(res: Response): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === "string") return data.detail;
    if (Array.isArray(data?.detail)) {
      return data.detail
        .map((d: { msg?: string }) => d.msg || JSON.stringify(d))
        .join("; ");
    }
    if (typeof data?.error?.message === "string") return data.error.message;
    if (typeof data?.message === "string") return data.message;
  } catch {
    // ignore json parse failure
  }
  return `Request failed with status ${res.status}`;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (
    options.body &&
    !(options.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
  });

  if (!res.ok) {
    throw new ApiError(await parseError(res), res.status);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function loginWithPassword(
  tenant: string,
  email: string,
  password: string
): Promise<TokenResponse> {
  return request<TokenResponse>("/v1/auth/token", {
    method: "POST",
    body: JSON.stringify({ tenant, email, password }),
  });
}

export async function getMe(token: string): Promise<MeResponse> {
  return request<MeResponse>("/v1/me", {}, token);
}

export async function getHealthReady(): Promise<HealthResponse> {
  return request<HealthResponse>("/health/ready");
}

export async function listDocuments(token: string): Promise<DocumentItem[]> {
  return request<DocumentItem[]>("/v1/documents", {}, token);
}

export async function uploadDocument(
  token: string,
  file: File,
  title?: string,
  aclJson?: string
): Promise<DocumentUploadResponse> {
  const form = new FormData();
  form.append("file", file);
  if (title && title.trim()) {
    form.append("title", title.trim());
  }
  if (aclJson && aclJson.trim()) {
    form.append("acl", aclJson.trim());
  }
  return request<DocumentUploadResponse>(
    "/v1/documents",
    {
      method: "POST",
      body: form,
    },
    token
  );
}

export async function getJobStatus(
  token: string,
  jobId: string
): Promise<JobStatusResponse> {
  return request<JobStatusResponse>(`/v1/documents/jobs/${jobId}`, {}, token);
}

export async function deleteDocument(
  token: string,
  documentId: string
): Promise<void> {
  await request<unknown>(
    `/v1/documents/${documentId}`,
    { method: "DELETE" },
    token
  );
}

export async function listUsers(token: string): Promise<UserItem[]> {
  return request<UserItem[]>("/v1/users", {}, token);
}

export async function createUser(
  token: string,
  payload: { email: string; role: string; password?: string }
): Promise<UserItem> {
  return request<UserItem>(
    "/v1/users",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
    token
  );
}

export async function deleteUser(token: string, userId: string): Promise<void> {
  await request<unknown>(`/v1/users/${userId}`, { method: "DELETE" }, token);
}

export async function listApiKeys(token: string): Promise<ApiKeyItem[]> {
  return request<ApiKeyItem[]>("/v1/api-keys", {}, token);
}

export async function createApiKey(
  token: string,
  name: string
): Promise<CreateApiKeyResponse> {
  return request<CreateApiKeyResponse>(
    "/v1/api-keys",
    {
      method: "POST",
      body: JSON.stringify({ name }),
    },
    token
  );
}

export async function revokeApiKey(token: string, id: string): Promise<void> {
  await request<unknown>(
    `/v1/api-keys/${id}/revoke`,
    { method: "POST" },
    token
  );
}

export async function deleteApiKey(token: string, id: string): Promise<void> {
  await request<unknown>(`/v1/api-keys/${id}`, { method: "DELETE" }, token);
}

export async function getUsageSummary(
  token: string,
  days = 30
): Promise<UsageSummary> {
  return request<UsageSummary>(`/v1/usage?days=${days}`, {}, token);
}

export interface StreamAskCallbacks {
  onToken: (text: string) => void;
  onCitations: (citations: CitationItem[]) => void;
  onDone: (payload: AskDonePayload) => void;
  onError: (message: string) => void;
}

export async function streamAsk(
  token: string,
  payload: {
    question: string;
    top_k?: number;
    document_ids?: string[] | null;
    rerank?: boolean;
  },
  callbacks: StreamAskCallbacks,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/v1/ask`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({
      question: payload.question,
      top_k: payload.top_k ?? 5,
      document_ids: payload.document_ids ?? null,
      stream: true,
      rerank: payload.rerank ?? true,
    }),
    signal,
  });

  if (!res.ok) {
    throw new ApiError(await parseError(res), res.status);
  }

  if (!res.body) {
    throw new ApiError("Streaming response body is empty", 500);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let currentEvent = "message";
  let currentDataLines: string[] = [];

  const dispatchEvent = () => {
    if (currentDataLines.length === 0) {
      currentEvent = "message";
      return;
    }
    const rawData = currentDataLines.join("\n");
    currentDataLines = [];
    const ev = currentEvent;
    currentEvent = "message";

    try {
      const parsed = JSON.parse(rawData);
      if (ev === "token" && typeof parsed?.text === "string") {
        callbacks.onToken(parsed.text);
      } else if (ev === "citations" && Array.isArray(parsed)) {
        callbacks.onCitations(parsed as CitationItem[]);
      } else if (ev === "done") {
        callbacks.onDone(parsed as AskDonePayload);
      } else if (ev === "error") {
        callbacks.onError(
          parsed?.detail || parsed?.message || "Stream error occurred"
        );
      }
    } catch {
      if (ev === "token") {
        callbacks.onToken(rawData);
      }
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split(/\r?\n/);
    buffer = lines.pop() ?? "";

    for (const line of lines) {
      if (line === "") {
        dispatchEvent();
      } else if (line.startsWith("event:")) {
        currentEvent = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        currentDataLines.push(line.slice(5).trimStart());
      }
    }
  }
  if (currentDataLines.length > 0) {
    dispatchEvent();
  }
}
