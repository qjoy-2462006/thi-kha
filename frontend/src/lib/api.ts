/**
 * Typed backend API client + SSE listener (PRD §7, §6 `lib/api.ts`).
 *
 * All requests go through the same-origin `/api/*` proxy (next.config
 * rewrites), so the browser never learns the backend host.
 */

// ---------------------------------------------------------------- types

export type ProviderStatus = "active" | "rate_limited" | "error";

export type Provider = {
  id: string;
  name: string;
  api_key_masked: string;
  base_url: string | null;
  account_id: string | null;
  priority: number;
  is_active: boolean;
  status: ProviderStatus;
  created_at: string;
  models: string[];
};

export type ProviderTestResult = {
  ok: boolean;
  latency_ms: number;
  models: string[];
  error?: string | null;
  status: ProviderStatus;
};

export type ProviderCreateInput = {
  name: string;
  api_key: string;
  base_url?: string;
  account_id?: string;
  priority?: number;
};

export type BookStatus = "processing" | "completed" | "failed";

export type UsedProvider = { name: string; model: string; pages: string };

export type BookHistory = {
  id: string;
  original_filename: string;
  translated_filename: string;
  total_pages: number;
  completed_pages: number;
  status: BookStatus;
  used_providers: UsedProvider[];
  created_at: string;
};

export type HistoryList = { items: BookHistory[]; total: number };

export type Health = {
  db: "up" | "down";
  active_providers: number;
  network_ok: boolean;
};

export type ProgressData = {
  page: number;
  total_pages: number;
  completed_pages: number;
  percent: number;
  active_provider: string | null;
  model: string | null;
};

export type FailoverData = {
  from_provider: string;
  to_provider: string;
  reason: "429" | "quota" | "error";
  page: number;
};

// ------------------------------------------------------------- errors

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

/**
 * SSE goes STRAIGHT to the backend origin, not through the Next rewrite
 * proxy: the proxy truncates long-lived streams after ~30 s
 * (ERR_INCOMPLETE_CHUNKED_ENCODING). REST stays same-origin via rewrites;
 * the backend already allows this origin via CORS (PRD §7).
 */
const SSE_BASE = process.env.NEXT_PUBLIC_SSE_BASE || "http://localhost:8000";

// ------------------------------------------------------------ helpers

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Cannot reach the server. Is the backend running?");
  }
  if (!res.ok) {
    let detail = `Request failed (HTTP ${res.status}).`;
    try {
      const body: unknown = await res.json();
      if (
        body !== null &&
        typeof body === "object" &&
        "detail" in body &&
        typeof (body as { detail: unknown }).detail === "string"
      ) {
        detail = (body as { detail: string }).detail;
      }
    } catch {
      // Non-JSON error body — keep the generic message.
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

function jsonInit(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  };
}

// ----------------------------------------------------------- endpoints

export const api = {
  // System (PRD §7.4)
  health: () => request<Health>("/api/health"),

  // Providers (PRD §7.1)
  listProviders: () => request<Provider[]>("/api/providers"),
  createProvider: (input: ProviderCreateInput) =>
    request<Provider>("/api/providers", jsonInit("POST", input)),
  updateProvider: (id: string, patch: Partial<ProviderCreateInput> & { is_active?: boolean }) =>
    request<Provider>(`/api/providers/${id}`, jsonInit("PATCH", patch)),
  deleteProvider: (id: string) =>
    request<void>(`/api/providers/${id}`, { method: "DELETE" }),
  testProvider: (id: string) =>
    request<ProviderTestResult>(`/api/providers/${id}/test`, { method: "POST" }),
  refreshModels: (id: string) =>
    request<{ models: string[] }>(`/api/providers/${id}/models`),
  reorderProviders: (items: { id: string; priority: number }[]) =>
    request<Provider[]>("/api/providers/reorder", jsonInit("PUT", { items })),

  // Translation (PRD §7.2)
  uploadPdf: async (file: File): Promise<{ book_id: string; total_pages: number }> => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/translate/upload", { method: "POST", body: form });
  },
  startTranslation: (bookId: string, pageRange: string, font: string) =>
    request<{ book_id: string; status: string }>(
      `/api/translate/${bookId}/start`,
      jsonInit("POST", { page_range: pageRange, font }),
    ),
  cancelTranslation: (bookId: string) =>
    request<{ status: string }>(`/api/translate/${bookId}/cancel`, {
      method: "POST",
    }),

  // History (PRD §7.3)
  getHistory: (id: string) => request<BookHistory>(`/api/history/${id}`),
  listHistory: (opts: { search?: string; page?: number; pageSize?: number } = {}) => {
    const params = new URLSearchParams();
    if (opts.search) params.set("search", opts.search);
    if (opts.page) params.set("page", String(opts.page));
    if (opts.pageSize) params.set("page_size", String(opts.pageSize));
    const qs = params.toString();
    return request<HistoryList>(`/api/history${qs ? `?${qs}` : ""}`);
  },
  deleteHistory: (id: string) =>
    request<void>(`/api/history/${id}`, { method: "DELETE" }),
};

export const previewUrl = (id: string, version = 0) =>
  `/api/history/${id}/preview${version ? `?v=${version}` : ""}`;
export const downloadUrl = (id: string) => `/api/history/${id}/download`;

// ----------------------------------------------------------------- SSE

export type SseEventName =
  | "progress"
  | "page_done"
  | "failover"
  | "log"
  | "status"
  | "error";

export type SseEvent = { name: SseEventName; data: Record<string, unknown> };

export type SseState = "connecting" | "open" | "reconnecting" | "failed";

const SSE_EVENTS: SseEventName[] = [
  "progress",
  "page_done",
  "failover",
  "log",
  "status",
  "error",
];
const MAX_RECONNECT_ATTEMPTS = 5;

/**
 * Subscribe to a book's SSE stream.
 *
 * While the browser's EventSource is auto-retrying (readyState CONNECTING)
 * we just surface "reconnecting". If it dies fatally (readyState CLOSED,
 * e.g. HTTP 4xx/5xx), we reconnect manually with capped attempts
 * (PRD §5.3, §9) and finally report "failed" so the UI can offer a retry.
 * Returns a cleanup function.
 */
export function openBookEvents(
  bookId: string,
  onEvent: (event: SseEvent) => void,
  onState: (state: SseState) => void,
): () => void {
  let source: EventSource | null = null;
  let attempts = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let disposed = false;

  const connect = () => {
    if (disposed) return;
    source = new EventSource(`${SSE_BASE}/api/translate/${bookId}/events`);
    source.onopen = () => {
      attempts = 0;
      onState("open");
    };
    source.onerror = () => {
      if (disposed || source === null) return;
      if (source.readyState === EventSource.CLOSED) {
        source.close();
        scheduleReconnect();
      } else {
        onState("reconnecting"); // native retry in flight
      }
    };
    for (const name of SSE_EVENTS) {
      source.addEventListener(name, (ev) => {
        let data: Record<string, unknown> = {};
        try {
          data = JSON.parse((ev as MessageEvent<string>).data) as Record<
            string,
            unknown
          >;
        } catch {
          // Malformed payload — surface as a log line instead of crashing.
          data = { level: "error", message: "Malformed event payload." };
        }
        onEvent({ name, data });
      });
    }
  };

  const scheduleReconnect = () => {
    if (disposed) return;
    attempts += 1;
    if (attempts > MAX_RECONNECT_ATTEMPTS) {
      onState("failed");
      return;
    }
    onState("reconnecting");
    timer = setTimeout(connect, Math.min(1000 * 2 ** (attempts - 1), 8000));
  };

  connect();

  return () => {
    disposed = true;
    if (timer !== undefined) clearTimeout(timer);
    if (source !== null) source.close();
  };
}
