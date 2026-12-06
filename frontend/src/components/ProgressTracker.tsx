"use client";

import type { FailoverData, ProgressData } from "@/lib/api";

export type LogLine = {
  id: number;
  level: string;
  message: string;
};

/**
 * Live progress bar + active provider line + failover/event log
 * (PRD §3.3, §5.2).
 */
export default function ProgressTracker({
  progress,
  logs,
  sseState,
  onCancel,
  cancelling,
}: {
  progress: ProgressData | null;
  logs: LogLine[];
  sseState: string;
  onCancel: () => void;
  cancelling: boolean;
}) {
  const total = progress?.total_pages ?? 0;
  const done = progress?.completed_pages ?? 0;
  const percent = total > 0 ? Math.round((done / total) * 100) : 0;

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-medium text-slate-800">
          {progress
            ? `Translating page ${Math.min(progress.page, total)} of ${total}…`
            : "Starting translation…"}
          {progress?.active_provider && (
            <span className="ml-2 font-normal text-slate-500">
              Active provider: {progress.active_provider}
              {progress.model ? ` (${progress.model})` : ""}
            </span>
          )}
        </div>
        <div className="flex items-center gap-3">
          {sseState === "reconnecting" && (
            <span className="text-xs font-medium text-amber-600">
              reconnecting…
            </span>
          )}
          <button
            type="button"
            onClick={onCancel}
            disabled={cancelling}
            className="rounded-md border border-red-300 px-3 py-1 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
          >
            {cancelling ? "Cancelling…" : "Cancel"}
          </button>
        </div>
      </div>

      <div className="mt-3 h-2.5 w-full overflow-hidden rounded-full bg-slate-100">
        <div
          className="h-full rounded-full bg-blue-600 transition-all duration-500"
          style={{ width: `${percent}%` }}
          role="progressbar"
          aria-valuenow={percent}
          aria-valuemin={0}
          aria-valuemax={100}
        />
      </div>
      <div className="mt-1 flex justify-between text-xs text-slate-500">
        <span>
          {done} / {total || "?"} pages
        </span>
        <span>{percent}%</span>
      </div>

      <div
        className="mt-3 max-h-40 overflow-y-auto rounded-md bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-200"
        aria-label="Event log"
      >
        {logs.length === 0 ? (
          <span className="text-slate-500">Waiting for events…</span>
        ) : (
          logs.map((line) => (
            <div
              key={line.id}
              className={
                line.level === "error" || line.level === "warn"
                  ? "text-amber-400"
                  : line.level === "failover"
                    ? "text-orange-400"
                    : "text-slate-300"
              }
            >
              {line.message}
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/** Format a failover SSE payload as a readable log line. */
export function failoverLine(data: FailoverData): string {
  return `failover: ${data.from_provider} → ${data.to_provider} (HTTP ${data.reason}) on page ${data.page}`;
}
