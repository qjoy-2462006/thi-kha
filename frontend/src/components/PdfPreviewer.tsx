"use client";

import { downloadUrl, previewUrl } from "@/lib/api";

/**
 * Embedded single-pane Myanmar PDF viewer + download button (PRD §3.3, §5.2).
 * `version` busts the browser cache so a mid-job refresh re-reads the
 * incrementally rebuilt file (AC-3.3).
 */
export default function PdfPreviewer({
  bookId,
  version = 0,
  downloadFilename,
}: {
  bookId: string;
  version?: number;
  downloadFilename?: string;
}) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-4 py-2">
        <span className="text-sm font-medium text-slate-700">
          Myanmar PDF preview
        </span>
        <a
          href={downloadUrl(bookId)}
          download={downloadFilename}
          className="rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700"
        >
          Download{_mmSuffix(downloadFilename)}
        </a>
      </div>
      <iframe
        src={previewUrl(bookId, version)}
        title="Translated PDF preview"
        className="h-[480px] w-full rounded-b-lg bg-slate-100"
      />
    </div>
  );
}

function _mmSuffix(filename?: string): string {
  return filename ? "" : " PDF";
}
