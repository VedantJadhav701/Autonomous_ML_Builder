import { supabase, isSupabaseConfigured } from "./supabase";

export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "https://vedantjadhav701-autostack-engine.hf.space";

/** Authorization header for the signed-in user (empty when signed out or Supabase is not configured). */
export async function authHeaders(): Promise<Record<string, string>> {
  if (!isSupabaseConfigured) return {};
  const { data } = await supabase.auth.getSession(); // refreshes an expired token automatically
  const token = data.session?.access_token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** fetch() against the engine, with the user's token attached. `path` starts with "/". */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  for (const [k, v] of Object.entries(await authHeaders())) {
    if (!headers.has(k)) headers.set(k, v);
  }
  return fetch(`${API_BASE}${path}`, { ...init, headers });
}

/** Best human-readable message from an error response body (FastAPI uses `detail`). */
export function errorMessage(body: unknown, status: number, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (status === 401) return "Your session expired. Please sign in again.";
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  return `${fallback} (HTTP ${status}).`;
}

/** Downloads a file that needs authentication (window.open cannot send the Authorization header). */
export async function downloadFile(path: string, filename: string): Promise<void> {
  const res = await apiFetch(path);
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(errorMessage(body, res.status, "Download failed"));
  }
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
