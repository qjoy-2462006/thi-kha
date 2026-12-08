"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import ConfirmDialog from "@/components/ConfirmDialog";
import {
  api,
  ApiError,
  downloadUrl,
  previewUrl,
  type BookHistory,
} from "@/lib/api";

const PAGE_SIZE = 20;

const STATUS_STYLES: Record<string, string> = {
  completed: "border-emerald-200 bg-emerald-50 text-emerald-700",
  processing: "border-blue-200 bg-blue-50 text-blue-700",
  failed: "border-red-200 bg-red-50 text-red-700",
};

/** Translation history: search, preview, download, delete (PRD §5.2 view 2). */
export default function HistoryPage() {
  const [search, setSearch] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<BookHistory[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<BookHistory | null>(null);
  const [deleting, setDeleting] = useState(false);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const load = useCallback(async (term: string, p: number) => {
    setLoading(true);
    try {
      const res = await api.listHistory({ search: term, page: p, pageSize: PAGE_SIZE });
      setItems(res.items);
      setTotal(res.total);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed to load history.");
    } finally {
      setLoading(false);
    }
  }, []);

  // Debounced search (AC-4.2: case-insensitive substring via backend).
  useEffect(() => {
    clearTimeout(searchTimer.current);
    searchTimer.current = setTimeout(() => {
      setAppliedSearch(search);
      setPage(1);
    }, 300);
    return () => clearTimeout(searchTimer.current);
  }, [search]);

  useEffect(() => {
    // Defer to a microtask so no setState runs synchronously inside the
    // effect (react-hooks/set-state-in-effect); behavior is identical.
    queueMicrotask(() => {
      void load(appliedSearch, page);
    });
  }, [appliedSearch, page, load]);

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await api.deleteHistory(pendingDelete.id);
      setPendingDelete(null);
      await load(appliedSearch, page);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Delete failed.");
      setPendingDelete(null);
    } finally {
      setDeleting(false);
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasQuery = appliedSearch.trim().length > 0;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-xl font-semibold">History</h1>
        <input
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search by filename…"
          className="w-64 rounded-md border border-slate-300 px-3 py-1.5 text-sm focus:border-blue-500 focus:outline-none"
          aria-label="Search history"
        />
      </div>

      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
          {error}
        </div>
      )}

      {loading ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : items.length === 0 ? (
        <div className="rounded-lg border border-slate-200 bg-white p-10 text-center text-sm text-slate-600">
          {hasQuery
            ? `No books match “${appliedSearch}”.`
            : "No translations yet — start one from the Translate tab."}
        </div>
      ) : (
        <ul className="space-y-3">
          {items.map((book) => (
            <li
              key={book.id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-4 py-3"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-slate-800">
                  {book.original_filename}
                </p>
                <p className="mt-0.5 text-xs text-slate-500">
                  {book.completed_pages}/{book.total_pages} pages ·{" "}
                  {new Date(book.created_at).toLocaleString()}
                </p>
              </div>

              <div className="flex items-center gap-2">
                <span
                  className={`rounded-full border px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[book.status] ?? STATUS_STYLES.failed}`}
                >
                  {book.status}
                </span>
                {/* Preview only exists once translated output does: a failed
                    book's partial output was discarded, and a book with 0
                    completed pages has no output file yet (404). */}
                {book.status !== "failed" && book.completed_pages > 0 && (
                  <a
                    href={previewUrl(book.id)}
                    target="_blank"
                    rel="noreferrer"
                    className="rounded-md border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Preview
                  </a>
                )}
                {book.status === "completed" && (
                  <a
                    href={downloadUrl(book.id)}
                    download={book.translated_filename}
                    className="rounded-md border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Download
                  </a>
                )}
                <button
                  type="button"
                  onClick={() => setPendingDelete(book)}
                  className="rounded-md border border-red-300 px-3 py-1.5 text-sm font-medium text-red-700 hover:bg-red-50"
                >
                  Delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {totalPages > 1 && (
        <div className="flex items-center justify-center gap-3 text-sm">
          <button
            type="button"
            disabled={page <= 1 || loading}
            onClick={() => setPage((p) => p - 1)}
            className="rounded-md border border-slate-300 px-3 py-1.5 disabled:opacity-40"
          >
            Previous
          </button>
          <span className="text-slate-600">
            Page {page} of {totalPages}
          </span>
          <button
            type="button"
            disabled={page >= totalPages || loading}
            onClick={() => setPage((p) => p + 1)}
            className="rounded-md border border-slate-300 px-3 py-1.5 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="Delete translation?"
          message={`“${pendingDelete.original_filename}” and its Myanmar PDF will be permanently removed. This cannot be undone.`}
          busy={deleting}
          onConfirm={confirmDelete}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}
