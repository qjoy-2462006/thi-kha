"use client";

import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "@/components/ConfirmDialog";
import ProviderForm from "@/components/ProviderForm";
import {
  api,
  ApiError,
  type Provider,
  type ProviderTestResult,
} from "@/lib/api";

const STATUS_STYLES: Record<string, string> = {
  active: "border-emerald-200 bg-emerald-50 text-emerald-700",
  rate_limited: "border-amber-200 bg-amber-50 text-amber-700",
  error: "border-red-200 bg-red-50 text-red-700",
};

/** Providers & API keys settings (PRD §5.2 view 3, §5.3). */
export default function SettingsPage() {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<
    { id: string; result: ProviderTestResult } | null
  >(null);
  const [pendingDelete, setPendingDelete] = useState<Provider | null>(null);
  const [deleting, setDeleting] = useState(false);

  const load = useCallback(async () => {
    try {
      setProviders(await api.listProviders());
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed to load providers.");
    }
  }, []);

  useEffect(() => {
    // Defer to a microtask so no setState runs synchronously inside the
    // effect (react-hooks/set-state-in-effect); behavior is identical.
    queueMicrotask(() => {
      void load();
    });
  }, [load]);

  const mutate = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Operation failed.");
    }
  };

  const move = async (index: number, delta: -1 | 1) => {
    if (!providers) return;
    const target = index + delta;
    if (target < 0 || target >= providers.length) return;
    const reordered = [...providers];
    [reordered[index], reordered[target]] = [reordered[target], reordered[index]];
    // UI keeps priorities contiguous, starting at 1 (PRD §4.1).
    await mutate(() =>
      api.reorderProviders(
        reordered.map((p, i) => ({ id: p.id, priority: i + 1 })),
      ),
    );
  };

  const test = async (id: string) => {
    setTesting(id);
    setTestResult(null);
    try {
      const result = await api.testProvider(id);
      setTestResult({ id, result });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Test failed.");
    } finally {
      setTesting(null);
    }
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    await mutate(() => api.deleteProvider(pendingDelete.id));
    setDeleting(false);
    setPendingDelete(null);
  };

  if (providers === null) {
    return <p className="text-sm text-slate-500">Loading…</p>;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Settings — Providers</h1>
        <ProviderForm onCreated={() => void load()} />
      </div>

      <p className="text-sm text-slate-600">
        Priority runs top to bottom: the first active provider is tried first;
        on rate limits the engine fails over automatically.
      </p>

      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
          {error}
        </div>
      )}

      {providers.length === 0 ? (
        <div className="rounded-lg border border-slate-200 bg-white p-10 text-center text-sm text-slate-600">
          No providers yet — add your first API key above.
        </div>
      ) : (
        <ul className="space-y-3">
          {providers.map((provider, index) => (
            <li
              key={provider.id}
              className="rounded-lg border border-slate-200 bg-white p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <span className="text-xs font-semibold text-slate-400">
                    #{index + 1}
                  </span>
                  <div>
                    <p className="text-sm font-medium text-slate-800">
                      {provider.name}
                    </p>
                    <p className="text-xs text-slate-500">
                      {provider.api_key_masked}
                      {provider.base_url ? ` · ${provider.base_url}` : ""}
                    </p>
                  </div>
                  <span
                    className={`rounded-full border px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[provider.status] ?? STATUS_STYLES.error}`}
                  >
                    {provider.status}
                  </span>
                  {!provider.is_active && (
                    <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs font-medium text-slate-500">
                      inactive
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => void move(index, -1)}
                    disabled={index === 0}
                    aria-label={`Move ${provider.name} up`}
                    className="rounded-md border border-slate-300 px-2 py-1 text-sm disabled:opacity-40"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    onClick={() => void move(index, 1)}
                    disabled={index === providers.length - 1}
                    aria-label={`Move ${provider.name} down`}
                    className="rounded-md border border-slate-300 px-2 py-1 text-sm disabled:opacity-40"
                  >
                    ↓
                  </button>
                  <label className="ml-1 flex items-center gap-1.5 text-xs text-slate-600">
                    <input
                      type="checkbox"
                      checked={provider.is_active}
                      onChange={(e) =>
                        void mutate(() =>
                          api.updateProvider(provider.id, {
                            is_active: e.target.checked,
                          }),
                        )
                      }
                    />
                    active
                  </label>
                  <button
                    type="button"
                    onClick={() => void test(provider.id)}
                    disabled={testing !== null}
                    className="ml-1 rounded-md border border-slate-300 px-3 py-1 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {testing === provider.id ? "Testing…" : "Test"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingDelete(provider)}
                    className="rounded-md border border-red-300 px-3 py-1 text-sm font-medium text-red-700 hover:bg-red-50"
                  >
                    Delete
                  </button>
                </div>
              </div>

              {provider.models.length > 0 ? (
                <p className="mt-2 truncate text-xs text-slate-500">
                  models: {provider.models.join(", ")}
                </p>
              ) : (
                <p className="mt-2 text-xs text-slate-400">
                  No models discovered yet — run Test or re-save the provider.
                </p>
              )}

              {testResult?.id === provider.id && (
                <div
                  className={`mt-2 rounded-md px-3 py-2 text-xs ${testResult.result.ok ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700"}`}
                >
                  {testResult.result.ok
                    ? `OK — ${testResult.result.latency_ms} ms · ${testResult.result.models.length} model(s)`
                    : `Failed — ${testResult.result.error ?? "unknown error"}`}
                  {testResult.result.models.length > 0 && (
                    <span className="block pt-1">
                      {testResult.result.models.join(", ")}
                    </span>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="Delete provider?"
          message={`“${pendingDelete.name}” and its API key will be removed. Past translation logs keep their model records.`}
          busy={deleting}
          onConfirm={confirmDelete}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}
