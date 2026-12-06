"use client";

import { useCallback, useRef, useState } from "react";

const MAX_UPLOAD_MB = 100; // PRD §5.3 default, matches backend max_upload_mb

/**
 * Drag & drop (or click-to-browse) PDF upload zone with client-side type
 * and size validation before anything hits the network (PRD §5.2, §5.3).
 */
export default function UploadDropzone({
  disabled = false,
  selected,
  onFile,
  onClear,
}: {
  disabled?: boolean;
  selected: File | null;
  onFile: (file: File) => void;
  onClear: () => void;
}) {
  const [dragOver, setDragOver] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const accept = useCallback(
    (file: File | undefined | null) => {
      if (!file) return;
      if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
        setError("Only PDF files are supported.");
        return;
      }
      if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
        setError(`File is larger than ${MAX_UPLOAD_MB} MB.`);
        return;
      }
      setError(null);
      onFile(file);
    },
    [onFile],
  );

  return (
    <div>
      <div
        role="button"
        tabIndex={0}
        aria-label="Upload a PDF"
        onClick={() => !disabled && inputRef.current?.click()}
        onKeyDown={(e) => {
          if ((e.key === "Enter" || e.key === " ") && !disabled) {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          if (!disabled) accept(e.dataTransfer.files?.[0]);
        }}
        className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-10 text-center transition-colors ${
          dragOver
            ? "border-blue-500 bg-blue-50"
            : "border-slate-300 bg-white hover:border-slate-400"
        } ${disabled ? "cursor-not-allowed opacity-60" : ""}`}
      >
        <input
          ref={inputRef}
          type="file"
          accept="application/pdf,.pdf"
          className="hidden"
          onChange={(e) => {
            accept(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        {selected ? (
          <div className="flex flex-col items-center gap-1">
            <span className="text-sm font-medium text-slate-800">
              {selected.name}
            </span>
            <span className="text-xs text-slate-500">
              {(selected.size / 1024 / 1024).toFixed(2)} MB
            </span>
            {!disabled && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onClear();
                }}
                className="mt-1 text-xs font-medium text-blue-600 hover:underline"
              >
                Choose a different file
              </button>
            )}
          </div>
        ) : (
          <>
            <span className="text-sm font-medium text-slate-700">
              Drag &amp; drop an English PDF here
            </span>
            <span className="mt-1 text-xs text-slate-500">
              or click to browse — PDF only, up to {MAX_UPLOAD_MB} MB
            </span>
          </>
        )}
      </div>
      {error && <p className="mt-2 text-sm text-red-600">{error}</p>}
    </div>
  );
}
