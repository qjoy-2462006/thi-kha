"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import PdfPreviewer from "@/components/PdfPreviewer";
import ProgressTracker, {
  failoverLine,
  type LogLine,
} from "@/components/ProgressTracker";
import UploadDropzone from "@/components/UploadDropzone";
import {
  api,
  ApiError,
  openBookEvents,
  type FailoverData,
  type ProgressData,
  type Provider,
  type SseState,
} from "@/lib/api";

type Phase = "idle" | "uploading" | "running" | "completed" | "failed";

const RANGE_RE = /^(all|\d{1,6}(-\d{1,6})?)$/i;

/** Translate workspace (PRD §5.2 view 1, §3.3). */
export default function TranslatePage() {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [file, setFile] = useState<File | null>(null);
  const [pageRange, setPageRange] = useState("all");
  const [font, setFont] = useState("noto");
  const [rangeError, setRangeError] = useState<string | null>(null);
  const [bookId, setBookId] = useState<string | null>(null);
  const [translatedName, setTranslatedName] = useState<string | undefined>();
  const [progress, setProgress] = useState<ProgressData | null>(null);
  const [logs, setLogs] = useState<LogLine[]>([]);
  const [sseState, setSseState] = useState<SseState>("connecting");
  const [sseEpoch, setSseEpoch] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [previewVersion, setPreviewVersion] = useState(0);
  const logIdRef = useRef(0);

  useEffect(() => {
    api
      .listProviders()
      .then(setProviders)
      .catch((e: unknown) =>
        setError(e instanceof ApiError ? e.message : "Failed to load providers."),
      );
  }, []);

  const pushLog = useCallback((level: string, message: string) => {
    setLogs((prev) => [
      ...prev.slice(-199),
      { id: ++logIdRef.current, level, message },
    ]);
  }, []);

  // Live SSE while the job runs (PRD §7.2, §5.3 reconnect).
  useEffect(() => {
    if (phase !== "running" || !bookId) return;
    const close = openBookEvents(
      bookId,
      (ev) => {
        switch (ev.name) {
          case "progress":
            setProgress(ev.data as unknown as ProgressData);
            break;
          case "page_done":
            setPreviewVersion((v) => v + 1); // refresh mid-job preview (AC-3.3)
            break;
          case "failover":
            pushLog("failover", failoverLine(ev.data as unknown as FailoverData));
            break;
          case "log": {
            const d = ev.data as { level?: string; message?: string };
            pushLog(d.level ?? "info", d.message ?? "");
            break;
          }
          case "error": {
            const d = ev.data as { message?: string };
            pushLog("error", d.message ?? "Unknown error.");
            break;
          }
          case "status": {
            const d = ev.data as { status?: string; message?: string };
            if (d.status === "completed") {
              setPhase("completed");
              pushLog("info", "Translation complete.");
            } else if (d.status === "failed" || d.status === "cancelled") {
              // PRD §7.2: cancel arrives as status "cancelled"; the row is
              // stored as failed, so the UI shows the same terminal state.
              setPhase("failed");
              pushLog("error", d.message ?? "Translation failed.");
            }
            break;
          }
        }
      },
      setSseState,
    );
    return close;
  }, [phase, bookId, sseEpoch, pushLog]);

  // Fetch the finished record so the download name is exact (AC-3.4).
  useEffect(() => {
    if (phase !== "completed" || !bookId) return;
    api
      .getHistory(bookId)
      .then((b) => setTranslatedName(b.translated_filename))
      .catch(() => undefined);
  }, [phase, bookId]);

  const start = async () => {
    setError(null);
    if (!file) {
      setError("Choose a PDF first.");
      return;
    }
    const range = pageRange.trim() || "all";
    if (!RANGE_RE.test(range)) {
      setRangeError('Use "all", "7", or "1-25".');
      return;
    }
    setRangeError(null);
    setPhase("uploading");
    try {
      const uploaded = await api.uploadPdf(file);
      setBookId(uploaded.book_id);
      setProgress({
        page: 0,
        total_pages: uploaded.total_pages,
        completed_pages: 0,
        percent: 0,
        active_provider: null,
        model: null,
      });
      await api.startTranslation(uploaded.book_id, range, font);
      setLogs([]);
      setPreviewVersion(0);
      setCancelling(false); // entering running: drop any stale cancel flag
      setPhase("running");
    } catch (e) {
      setPhase("idle");
      setError(e instanceof ApiError ? e.message : "Upload failed.");
    }
  };

  const retry = async () => {
    if (!bookId) return;
    setError(null);
    try {
      await api.startTranslation(bookId, pageRange.trim() || "all", font);
      setLogs([]);
      setProgress(null);
      setPreviewVersion(0);
      setCancelling(false); // entering running: drop any stale cancel flag
      setPhase("running");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not restart.");
    }
  };

  const cancel = async () => {
    if (!bookId) return;
    setCancelling(true);
    try {
      await api.cancelTranslation(bookId);
    } catch (e) {
      setCancelling(false);
      setError(e instanceof ApiError ? e.message : "Cancel failed.");
    }
  };

  const reset = () => {
    setPhase("idle");
    setBookId(null);
    setFile(null);
    setProgress(null);
    setLogs([]);
    setTranslatedName(undefined);
    setError(null);
    setPreviewVersion(0);
    setRangeError(null);
  };

  const activeCount = providers?.filter((p) => p.is_active).length ?? 0;
  const totalPages = progress?.total_pages ?? 0;

  if (providers === null) {
    return <p className="text-sm text-slate-500">Loading…</p>;
  }

  // Empty state: no providers configured (PRD §5.3).
  if (activeCount === 0) {
    return (
      <div className="rounded-lg border border-slate-200 bg-white p-10 text-center">
        <h1 className="text-lg font-semibold">No active providers yet</h1>
        <p className="mt-2 text-sm text-slate-600">
          Add at least one AI provider (API key) in Settings before starting a
          translation.
        </p>
        <Link
          href="/settings"
          className="mt-4 inline-block rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
        >
          Open Settings
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Translate</h1>

      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
          {error}
        </div>
      )}

      {(phase === "idle" || phase === "uploading") && (
        <div className="rounded-lg border border-slate-200 bg-white p-5">
          <UploadDropzone
            disabled={phase === "uploading"}
            selected={file}
            onFile={setFile}
            onClear={() => setFile(null)}
          />

          <div className="mt-4 flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
              Page range
              <input
                type="text"
                value={pageRange}
                onChange={(e) => setPageRange(e.target.value)}
                placeholder="all or 1-25"
                disabled={phase === "uploading"}
                className="w-40 rounded-md border border-slate-300 px-3 py-1.5 font-normal text-slate-900 focus:border-blue-500 focus:outline-none"
              />
            </label>
            {file && (
              <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
                Font
                <select
                  value={font}
                  onChange={(e) => setFont(e.target.value)}
                  disabled={phase === "uploading"}
                  className="w-48 rounded-md border border-slate-300 bg-white px-3 py-1.5 font-normal text-slate-900 focus:border-blue-500 focus:outline-none"
                >
                  <option value="noto">Noto Sans Myanmar</option>
                  <option value="padauk">Padauk</option>
                </select>
              </label>
            )}
            <button
              type="button"
              onClick={start}
              disabled={phase === "uploading" || !file}
              className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {phase === "uploading" ? "Uploading…" : "Start Translation"}
            </button>
          </div>
          {rangeError && (
            <p className="mt-2 text-sm text-red-600">{rangeError}</p>
          )}
        </div>
      )}

      {phase === "running" && bookId && (
        <>
          {sseState === "failed" && (
            <div className="flex items-center justify-between rounded-md border border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-800">
              <span>Live updates disconnected.</span>
              <button
                type="button"
                onClick={() => setSseEpoch((e) => e + 1)}
                className="font-medium underline"
              >
                Reconnect
              </button>
            </div>
          )}
          <ProgressTracker
            progress={progress}
            logs={logs}
            sseState={sseState}
            onCancel={cancel}
            cancelling={cancelling}
          />
          {totalPages > 0 && previewVersion > 0 && (
            <PdfPreviewer bookId={bookId} version={previewVersion} />
          )}
        </>
      )}

      {phase === "completed" && bookId && (
        <div className="space-y-4">
          <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
            Translation complete — {translatedName ?? "your Myanmar PDF"} is
            ready.
          </div>
          <PdfPreviewer
            bookId={bookId}
            version={previewVersion}
            downloadFilename={translatedName}
          />
          <button
            type="button"
            onClick={reset}
            className="rounded-md border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Translate another PDF
          </button>
        </div>
      )}

      {phase === "failed" && bookId && (
        <div className="space-y-4">
          <div className="rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {logs.find((l) => l.level === "error")?.message ??
              "Translation failed."}{" "}
            The partial output was discarded.
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={retry}
              className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
            >
              Retry translation
            </button>
            <button
              type="button"
              onClick={reset}
              className="rounded-md border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Start over
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
