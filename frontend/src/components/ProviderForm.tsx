"use client";

import { useState } from "react";
import { api, ApiError, type Provider } from "@/lib/api";

/**
 * Add-provider form (PRD §5.2 view 3): name + API key required,
 * base URL / account ID optional. On success the parent refreshes the list
 * (backend triggers model discovery during POST).
 */
export default function ProviderForm({
  onCreated,
}: {
  onCreated: (provider: Provider) => void;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [accountId, setAccountId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = () => {
    setName("");
    setApiKey("");
    setBaseUrl("");
    setAccountId("");
    setError(null);
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !apiKey.trim()) {
      setError("Provider name and API key are required.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const provider = await api.createProvider({
        name: name.trim(),
        api_key: apiKey.trim(),
        base_url: baseUrl.trim() || undefined,
        account_id: accountId.trim() || undefined,
      });
      onCreated(provider);
      reset();
      setOpen(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to add provider.");
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
      >
        Add Provider
      </button>
    );
  }

  return (
    <form
      onSubmit={submit}
      className="rounded-lg border border-slate-200 bg-white p-5"
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
          Provider name *
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Groq"
            className="rounded-md border border-slate-300 px-3 py-1.5 font-normal focus:border-blue-500 focus:outline-none"
          />
        </label>
        <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
          API key *
          <input
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            type="password"
            autoComplete="off"
            placeholder="sk-…"
            className="rounded-md border border-slate-300 px-3 py-1.5 font-normal focus:border-blue-500 focus:outline-none"
          />
        </label>
        <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
          Base URL <span className="font-normal text-slate-400">(optional)</span>
          <input
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://api.example.com/v1"
            className="rounded-md border border-slate-300 px-3 py-1.5 font-normal focus:border-blue-500 focus:outline-none"
          />
        </label>
        <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
          Account ID <span className="font-normal text-slate-400">(optional)</span>
          <input
            value={accountId}
            onChange={(e) => setAccountId(e.target.value)}
            className="rounded-md border border-slate-300 px-3 py-1.5 font-normal focus:border-blue-500 focus:outline-none"
          />
        </label>
      </div>

      {error && <p className="mt-3 text-sm text-red-600">{error}</p>}

      <div className="mt-4 flex gap-2">
        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          {busy ? "Saving & discovering models…" : "Save Provider"}
        </button>
        <button
          type="button"
          onClick={() => {
            setOpen(false);
            reset();
          }}
          disabled={busy}
          className="rounded-md border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
