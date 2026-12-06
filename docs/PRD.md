# Product Requirements Document (PRD): Thi Kha

**Version:** 1.0 (MVP)
**Status:** Approved for phased implementation
**Last Updated:** 2026-12-05

---

## 1. Product Overview & Repository Info

- **Product Name:** Thi Kha (သီချင်းခ)
- **App Icon:** Minimalist Book Icon (SVG / Favicon)
- **GitHub Repository:** `https://github.com/qjoy-2462006/thi-kha.git`
- **Local Workspace Path:** `/Users/qjoy/Q joy Learning Map/Programming Learning/thi-kha`
- **Deployment Target:** Local self-hosted web application via Docker (optimized for Intel MacBook Pro & cross-platform)
- **Core Objective:** Translate text-based English PDF books directly into Myanmar (Myanmar Unicode) using free AI APIs while preserving the original document layout (page structure, images, headings, tables).

### 1.1 Problem Statement

English books and documents are abundant, but Burmese readers often lack access to translated versions. Existing translation tools either translate plain text (destroying the original layout) or require expensive paid services. Thi Kha solves this by translating PDFs **in place**: the visual structure of the book is preserved while only the text content is replaced with Myanmar Unicode output.

### 1.2 Target Users

- Individual Burmese readers who want to read English PDF books in Burmese.
- Students and self-learners using English textbooks.
- Users who have free AI API keys (Google AI Studio, Groq, OpenRouter, Cloudflare Workers AI) and want to use them for document translation.

### 1.3 In Scope (MVP)

- Text-based (digital) English PDF upload, layout-preserving translation to Myanmar Unicode.
- Multi-provider API key management with automatic model discovery.
- Automatic failover / round-robin routing across providers on rate limits and errors.
- Real-time page-by-page progress via SSE, embedded Myanmar PDF preview, and download.
- Translation history persisted in PostgreSQL with preview / re-download / delete.

### 1.4 Out of Scope (MVP)

- OCR for scanned / image-only PDFs.
- Translation of non-English source languages (source language is English).
- User accounts, authentication, or multi-tenant cloud deployment.
- E-book formats other than PDF (EPUB, MOBI, DOCX).
- Fine-tuning or running local LLM models.
- Editable output (e.g., returning a DOCX or HTML version).

---

## 2. System Architecture & Tech Stack

### 2.1 Stack Summary

| Layer | Technology |
| :--- | :--- |
| **Containerization** | Docker & Docker Compose (lightweight footprint, no heavy local LLM models) |
| **Backend Runtime** | Python 3.14.6 (`python:3.14.6-slim`) |
| **Backend Framework** | FastAPI + Uvicorn (async task handling & SSE live progress streaming) |
| **Frontend Framework** | **Next.js (React) + TypeScript + Tailwind CSS** (responsive single-page dashboard) — *decision: 2026-12-05* |
| **PDF & Burmese Shaping Engine** | `PyMuPDF` (`pymupdf`) for extraction **and** rendering — MuPDF embeds HarfBuzz, so Myanmar stacking/ligatures/diacritics shape correctly (D3 decided 2026-12-05 after shaping spike; `uharfbuzz` + `ReportLab`/`WeasyPrint` dropped for MVP — fewer system dependencies) |
| **Database** | PostgreSQL 16 (host port `5432` exposed for direct inspection via **DBngin** or **TablePlus**) |
| **Progress Transport** | Server-Sent Events (SSE) — one-directional server → client progress stream |
| **Network / VPN** | Docker bridge/DNS pass-through to the host machine's VPN connection so all global AI providers work without geographical restrictions |

### 2.2 High-Level Data Flow

```text
[Browser: Next.js]
   │  1. POST /api/translate/upload  (multipart PDF)
   │  2. POST /api/translate/{id}/start  { page_range, font }
   │  3. GET  /api/translate/{id}/events  (SSE: progress / failover / done)
   ▼
[FastAPI Backend]
   │  translator_job (async background worker)
   │    ├─ pdf_extractor  → text blocks + bbox + font info (PyMuPDF)
   │    ├─ router_engine  → picks provider/key/model, handles 429 failover
   │    ├─ model_fetcher  → auto-discovers available models per key
   │    └─ pdf_builder    → HarfBuzz shaping + auto font-scaling render
   ▼
[PostgreSQL 16]  providers / books_history / translation_logs
[Local Volume]   ./data/pdfs/uploads  ·  ./data/pdfs/translated  (*_mm.pdf)
```

### 2.3 Key Architectural Decisions

| # | Decision | Rationale |
| :--- | :--- | :--- |
| A1 | **No local LLM** — all translation via external free AI APIs | Keeps container memory under 1 GB on Intel MacBook Pro |
| A2 | **SSE instead of WebSocket** for progress | One-directional data, simpler through Docker/nginx, auto-reconnect support in `EventSource` |
| A3 | **Background async worker inside FastAPI** (no Celery/Redis) | MVP simplicity; job state persisted in `books_history` so restarts can resume |
| A4 | **Translation unit = text block/paragraph**, not whole page | Preserves per-block bounding boxes; smaller payloads; cheaper failover resume |
| A5 | **API keys stored in PostgreSQL `providers` table**, never in source or `.env` | Keys are user-entered at runtime; `.env` holds only DB credentials |
| A6 | **Frontend: Next.js (App Router)** | Chosen 2026-12-05 over Vue 3; strong PDF viewer component ecosystem, TypeScript typing shared with API contracts |

---

## 3. Core Functional Requirements

### 3.1. Dynamic Provider & API Key Management

- **Custom Provider Setup:** Users can manually add and save Provider names (e.g., `Google AI Studio`, `Groq`, `OpenRouter`, `Cloudflare Workers AI`), API Keys, and optional Base URLs / Account IDs via the Settings UI.
- **Auto-Model Discovery:** No manual per-model selection required; the system automatically fetches and utilizes available/free models supported by the configured API key. Discovery runs on provider creation/test and can be refreshed manually.
- **Smart Auto-Routing & Failover Engine:**
  - If an active Provider/Key hits a Rate Limit (`HTTP 429`), Quota Exceeded, or API Error mid-translation, the system must automatically route/failover to the next available active Provider/Key/Model in the database and resume seamlessly from the current page without halting.
  - Supports priority ordering and round-robin load balancing across configured keys.
  - A provider that returns 429 is marked `rate_limited` (with a cool-down timestamp) and skipped until the cool-down expires or the user resets it.
  - Failover events are written to `translation_logs` and streamed to the UI in real time.
- **Connection Test:** Each provider has a "Test Connection" button that verifies the key (lightweight models-list or 1-token completion call) and displays latency + discovered model count.
- **Active/Inactive Toggle & Priority:** Users can disable a provider without deleting it, and reorder priority by drag or up/down controls.

**Acceptance criteria:**

- AC-1.1 A provider created with an invalid key fails the Test Connection with a clear error message; no partial provider row remains active.
- AC-1.2 With ≥2 active providers where the first returns 429, the job continues on the next provider within the same page and `translation_logs` records the failover (`status='failover'`).
- AC-1.3 Model list shown in Settings is fetched from the provider API, not hardcoded.
- AC-1.4 API keys are never returned in full by any API response (only a masked form, e.g., `sk-…abcd`).

### 3.2. PDF Processing & Layout Preservation Engine

- **Input Scope:** Accepts text-based PDFs only (OCR for scanned/image-only PDFs is out of scope). Uploads with no extractable text on any page are rejected with a clear error.
- **Element Separation:**
  - Images, vector graphics, tables, and page borders must remain untouched in their original positions.
  - Extracts exact bounding box coordinates (`x0, y0, x1, y1`), font sizes, and alignments for all text blocks.
- **Myanmar Unicode & Auto Font-Scaling:**
  - All translated output must conform to the **Myanmar Unicode Standard** (default font: `Noto Sans Myanmar` or `Padauk`, bundled in `backend/fonts/`).
  - Because Burmese text typically occupies more space than English, the engine must perform **Auto Font-Scaling** and smart line-wrapping so translated text fits cleanly inside the original bounding boxes without overlapping neighboring elements.
- **Rendering Rules:**
  - Original text in each target block is redacted/covered first, then Myanmar text is drawn in the same box.
  - Font-size fallback chain: original size → stepwise reduction (e.g., −0.5 pt per pass, floor at 60% of original or 6 pt) → line wrap → last-resort clipping with ellipsis (logged as a warning).
  - Right-to-left and complex stacking/ligatures/diacritics must render correctly via HarfBuzz shaping.
  - Page count of the output PDF must equal the input PDF page count.

**Acceptance criteria:**

- AC-2.1 For a sample 10-page English book, output PDF has identical page count, identical image placement, and no visible overlap between translated blocks.
- AC-2.2 All output text is valid Myanmar Unicode (no legacy Zawgyi codepoints).
- AC-2.3 Pages containing only images (zero text blocks) pass through byte-identical visually (no white-out rectangles drawn).
- AC-2.4 Untranslatable / overflowing blocks are logged with page number and block index instead of crashing the job.

### 3.3. Real-Time Progress & Single-Pane PDF Preview

- **Live Progress Tracking:** Displays real-time page-by-page translation progress (e.g., `Translating Page 12 of 150... | Active Provider: Groq`), percentage bar, and failover event logs in the UI.
- **Built-in Myanmar PDF Viewer:** Embedded single-pane PDF previewer allowing users to read and inspect the translated Burmese PDF directly inside the app.
- **Export & Download:** Allows downloading the final translated file named `[Original_File_Name]_mm.pdf`.
- **Cancellation:** Users can cancel a running job; the job stops at the next block boundary and status becomes `failed` with reason `cancelled` (partial output discarded).

**Acceptance criteria:**

- AC-3.1 SSE events reach the browser within 1 second of a page completing (localhost conditions).
- AC-3.2 Progress bar percentage = `completed_pages / total_pages` and matches `books_history.completed_pages`.
- AC-3.3 Preview renders the translated PDF while the job is still running (pages completed so far) and after completion.
- AC-3.4 Download filename matches `[Original_File_Name]_mm.pdf` exactly.

### 3.4. Translation History & Persistence

- Stores metadata and file paths of all translated books in PostgreSQL.
- Users can browse, preview, re-download, or delete past translations from the **History** tab at any time.
- Deleting a history entry also deletes its files from `./data/pdfs/` (DB row + files removed in one operation; DB row is the source of truth and is deleted last).

**Acceptance criteria:**

- AC-4.1 History lists entries newest-first with original filename, page counts, status, and creation date.
- AC-4.2 Search filters by filename substring, case-insensitive.
- AC-4.3 Delete removes both DB row and files; subsequent preview/download returns 404, not a broken stream.
- AC-4.4 Records survive container restart (persistent volume).

---

## 4. Database Schema Design (PostgreSQL 16)

Designed for easy inspection and management via **DBngin** or **TablePlus**.

| Table Name | Columns & Data Types | Description |
| :--- | :--- | :--- |
| **`providers`** | `id` (UUID, PK), `name` (VARCHAR), `api_key` (TEXT), `base_url` (VARCHAR, Nullable), `account_id` (VARCHAR, Nullable), `priority` (INT), `is_active` (BOOLEAN), `status` (VARCHAR: `active`/`rate_limited`/`error`), `created_at` (TIMESTAMP) | User-configured API providers, keys, and priority routing order |
| **`books_history`** | `id` (UUID, PK), `original_filename` (VARCHAR), `translated_filename` (VARCHAR), `file_path` (TEXT), `total_pages` (INT), `completed_pages` (INT), `status` (VARCHAR: `processing`/`completed`/`failed`), `used_providers` (JSONB), `created_at` (TIMESTAMP) | History and status of all translated PDF books |
| **`translation_logs`** | `id` (SERIAL, PK), `book_id` (UUID, FK), `page_number` (INT), `provider_id` (UUID, FK), `model_used` (VARCHAR), `status` (VARCHAR), `error_message` (TEXT, Nullable), `timestamp` (TIMESTAMP) | Audit logs for auto-routing failovers, rate limits, and page-level status |

### 4.1 Schema Notes & Constraints

- `providers.priority`: lower number = higher priority (1 is first). Unique on (`priority`) among `is_active = true` rows is *not* enforced (allows gaps), but UI keeps them contiguous.
- `providers.status` transitions: `active → rate_limited` (on 429), `rate_limited → active` (cool-down expiry or manual reset), `active → error` (auth/5xx failure), `error → active` (successful test).
- `books_history.status` transitions: `processing → completed` | `processing → failed` | `failed → processing` (resume). Invalid transitions are rejected by the service layer.
- `books_history.used_providers` (JSONB) stores an immutable snapshot array like `[{"name":"Groq","model":"llama-3.3-70b-versatile","pages":"1-58"}, …]` so historical records survive later provider deletions.
- `translation_logs.provider_id` is a FK to `providers` with `ON DELETE SET NULL` (logs survive provider deletion; `model_used` retains the factual record).
- Indexes: `books_history(created_at DESC)`, `translation_logs(book_id, page_number)`, `providers(priority)`.
- All timestamps are UTC.

---

## 5. User Interface (UI) Specification

### 5.1 Top Navigation Bar

- **Thi Kha** Logo (Minimalist Book Icon) + App Title
- Active Providers Count Badge & Network/VPN Status Indicator (derived from a lightweight backend health probe; green = at least one provider `active` + outbound network reachable)

### 5.2 Workspace Views (3 Main Tabs)

1. **Translate (Home):**
   - Drag & Drop PDF Upload Zone
   - Page Range Selector (`All` or Custom, e.g., `1-25`)
   - Font Picker (after file selection): output font `Noto Sans Myanmar` (default) or `Padauk`
   - "Start Translation" Button
   - Live Progress Bar & Provider Failover Status
   - Built-in Myanmar PDF Previewer & Download Button
2. **History:** Searchable list/cards of translated books with Preview, Download, and Delete actions.
3. **Settings (Providers & Keys):**
   - Add New Provider Form (`Provider Name`, `API Key`, `Optional Base URL / Account ID`)
   - Priority Sorting (drag / up-down)
   - Active/Inactive Toggle
   - Test Connection Button (shows latency + discovered models)

### 5.3 UI States & Error Handling

- Upload validates type (`application/pdf`) and size (default max 100 MB) before sending.
- Empty states for: no providers configured (Translate tab shows a prompt linking to Settings), no history, no models discovered.
- SSE disconnect triggers automatic `EventSource` reconnection; UI shows "reconnecting…" without losing progress.
- All destructive actions (delete history, delete provider) require a confirm dialog.

---

## 6. Project Folder Structure

```text
thi-kha/
├── .gitignore                       # Ignores .env, data/, *.pdf, node_modules, __pycache__
├── docker-compose.yml               # Orchestrates frontend, backend, and postgres containers
├── .env.example                     # Environment variables template (DB credentials, ports)
├── README.md                        # Project overview & Docker setup guide
│
├── docs/
│   └── PRD.md                       # Complete Product Requirements Document
│
├── data/                            # Persistent local volumes (Git-ignored)
│   ├── postgres/                    # PostgreSQL 16 data directory (TablePlus/DBngin compatible)
│   └── pdfs/
│       ├── uploads/                 # Temporary original English PDFs
│       └── translated/              # Final generated Myanmar Unicode PDFs (*_mm.pdf)
│
├── backend/                         # Python 3.14.6 FastAPI Service
│   ├── Dockerfile                   # python:3.14.6-slim + PyMuPDF build dependencies
│   ├── requirements.txt             # fastapi, uvicorn, pymupdf, sqlalchemy, asyncpg, httpx, alembic
│   ├── requirements-dev.txt         # pytest, pytest-asyncio
│   ├── pytest.ini                   # asyncio mode + pythonpath
│   ├── fonts/                       # Bundled Myanmar Unicode fonts (OFL texts included)
│   │   ├── NotoSansMyanmar-Regular.ttf
│   │   ├── NotoSansMyanmar-Bold.ttf
│   │   ├── Padauk-Regular.ttf
│   │   ├── Padauk-Bold.ttf
│   │   ├── OFL-NotoSansMyanmar.txt
│   │   └── OFL-Padauk.txt
│   └── app/
│       ├── main.py                  # FastAPI entry point, CORS, SSE progress endpoints
│       ├── config.py                # App & DB configuration settings
│       ├── database.py              # Async SQLAlchemy engine & session setup
│       ├── models/                  # PostgreSQL ORM models
│       │   ├── provider.py
│       │   ├── book.py
│       │   └── log.py
│       ├── schemas/                 # Pydantic request/response validation schemas
│       │   ├── provider_schema.py
│       │   └── book_schema.py
│       ├── api/                     # REST & Streaming routes
│       │   ├── routes_providers.py  # CRUD & auto-fetch models for API keys
│       │   ├── routes_translate.py  # PDF upload, start job, SSE live progress
│       │   └── routes_history.py    # List, preview stream, download, delete books
│       └── services/                # Core business logic engines
│           ├── router_engine.py     # Multi-provider auto-routing & failover manager
│           ├── model_fetcher.py     # Auto-discovers available models per provider key
│           ├── pdf_extractor.py     # Extracts text blocks & bounding boxes via PyMuPDF
│           ├── pdf_builder.py       # Renders Myanmar Unicode (MuPDF/HarfBuzz) & auto-scaling
│           └── translator_job.py    # Async background worker coordinating page translation
│   └── tests/                       # pytest suite (isolated thikha_test DB + PDF engine tests)
│       ├── conftest.py
│       ├── test_providers.py
│       ├── test_model_fetcher.py
│       └── test_pdf_engine.py
│
└── frontend/                        # Next.js (React) Web Application
    ├── Dockerfile                   # Node 22 Alpine lightweight build
    ├── package.json
    ├── public/
    │   └── book-icon.svg            # Thi Kha minimalist book logo & favicon
    └── src/
        ├── app/
        │   ├── page.tsx             # Translate Workspace (Upload, Progress, PDF Preview)
        │   ├── history/page.tsx     # Translated Books History view
        │   └── settings/page.tsx    # Add Provider & API Key Setup view
        ├── components/
        │   ├── Navbar.tsx           # Header with Thi Kha Book Icon & status badge
        │   ├── UploadDropzone.tsx   # PDF drag-and-drop & client-side validation
        │   ├── ProgressTracker.tsx  # Live progress bar & active provider failover status
        │   ├── PdfPreviewer.tsx     # Embedded single-pane Myanmar PDF viewer
        │   └── ProviderForm.tsx     # Dynamic provider name & API key setup modal/form
        └── lib/
            └── api.ts               # Backend API client & SSE event listener
```

---

## 7. API Contract (REST + SSE)

Base URL: `http://localhost:8000` (backend), proxied by frontend at `/api/*`.

### 7.1 Providers

| Method & Path | Body / Params | Response | Notes |
| :--- | :--- | :--- | :--- |
| `GET /api/providers` | — | `Provider[]` (keys masked) | Ordered by `priority` |
| `POST /api/providers` | `{name, api_key, base_url?, account_id?, priority?}` | `Provider` | Triggers model discovery |
| `PATCH /api/providers/{id}` | partial fields (incl. `is_active`, `priority`) | `Provider` | |
| `DELETE /api/providers/{id}` | — | `204` | Logs keep `model_used`, FK set null |
| `POST /api/providers/{id}/test` | — | `{ok, latency_ms, models[]}` | Live key verification |
| `GET /api/providers/{id}/models` | — | `{models: string[]}` | Auto-model discovery refresh |
| `PUT /api/providers/reorder` | `{"items": [{id, priority}]}` | `Provider[]` | Bulk priority update |

### 7.2 Translation

| Method & Path | Body / Params | Response | Notes |
| :--- | :--- | :--- | :--- |
| `POST /api/translate/upload` | multipart `file` | `{book_id, total_pages}` | Saves to `data/pdfs/uploads/` |
| `POST /api/translate/{book_id}/start` | `{page_range: "all" \| "1-25", font: "noto" \| "padauk"}` | `{book_id, status:"processing"}` | Idempotent: rejects if already `processing`; unknown `font` → 422 |
| `GET /api/translate/{book_id}/events` | — | SSE stream | Progress events (below) |
| `POST /api/translate/{book_id}/cancel` | — | `{status:"failed"}` | Stops at block boundary |

**SSE event types** (`event:` field):

| Event | Payload |
| :--- | :--- |
| `progress` | `{page, total_pages, completed_pages, percent, active_provider, model}` |
| `page_done` | `{page, elapsed_ms}` |
| `failover` | `{from_provider, to_provider, reason: "429"\|"quota"\|"error", page}` |
| `log` | `{level, message, page?}` |
| `status` | `{status: "processing"\|"completed"\|"failed"\|"cancelled", message?}` |
| `error` | `{message, page?}` |

### 7.3 History

| Method & Path | Params | Response |
| :--- | :--- | :--- |
| `GET /api/history` | `?search=&page=&page_size=` | `{items: BookHistory[], total}` |
| `GET /api/history/{id}` | — | `BookHistory` |
| `GET /api/history/{id}/preview` | — | `application/pdf` stream (inline) |
| `GET /api/history/{id}/download` | — | `application/pdf` stream (attachment, `*_mm.pdf`) |
| `DELETE /api/history/{id}` | — | `204` (DB row + files) |

### 7.4 System

| Method & Path | Response |
| :--- | :--- |
| `GET /api/health` | `{db: "up"\|"down", active_providers: int, network_ok: bool}` — feeds navbar badge |

**Error format** (all endpoints): `{"detail": "<human-readable message>"}` with proper HTTP status (400 validation, 404 not found, 409 conflict, 502 upstream provider failure).

---

## 8. Git Workflow & Branching Strategy

- **Repository:** `https://github.com/qjoy-2462006/thi-kha.git`
- **Decision (2026-12-05):** Follow the global `GIT_WORKFLOW.md` — `develop` is the shared integration branch; `main` remains the stable release branch.
- **Branch Structure:**
  - `develop` — Integration branch; all feature branches merge here via pull request.
  - `main` — Stable production-ready branch, updated from `develop` at release points.
  - `feat/docker-db` — Docker Compose, PostgreSQL 16 setup, and SQLAlchemy models.
  - `feat/backend-engine` — Python 3.14.6 FastAPI, multi-provider auto-routing failover, and PDF layout engine.
  - `feat/frontend-ui` — Next.js dashboard, PDF previewer, and Settings UI.
- **Commit Message Convention:**
  - `docs:` — Documentation and PRD updates (`docs: add complete PRD`)
  - `feat:` — New features (`feat: implement auto-routing failover engine`)
  - `fix:` — Bug fixes
  - `chore:` — Docker, dependency, and configuration updates
- **Security Rule:** `.env` and `data/` directories are strictly excluded via `.gitignore`. All user API keys are stored locally inside the PostgreSQL `providers` table and never committed to GitHub. Never use `git add .`; stage exact paths.

---

## 9. Non-Functional Requirements

- **Lightweight Resource Footprint:** Total Docker container memory usage (Frontend + Backend + PostgreSQL) must remain under `1GB RAM` to run smoothly and coolly on an Intel MacBook Pro.
- **Fault Tolerance:** If an API key hits a rate limit or fails mid-book, translation must resume from the exact failed page/chunk using the next active provider without restarting from page 1.
- **Data Persistence:** Database records and translated PDFs must persist across container restarts via local Docker volume mounts (`./data/postgres` and `./data/pdfs`).
- **Bounded Retries & Timeouts:** Each provider API call has a timeout (default 60 s) and at most 3 retries with exponential backoff before failover; SSE clients reconnect with capped attempts.
- **Startup & Recovery:** On backend start, any book stuck in `processing` is marked `failed` (reason `restart`) or offered for resume — no orphaned `processing` rows.
- **Localization:** UI chrome may be bilingual (Burmese/English), but all translated PDF output is Myanmar Unicode only.
- **Observability:** Backend logs page-level events to `translation_logs`; container logs use structured level prefixes (`INFO/WARN/ERROR`).

---

## 10. AI Coding Agent Execution Guidelines

When an AI Agent is tasked with implementing this PRD, it must strictly adhere to the following workflow:

1. **Branch Isolation:** Never commit directly to `main` or `develop`. Create and switch to the corresponding feature branch (`feat/docker-db`, `feat/backend-engine`, or `feat/frontend-ui`) before writing code, and merge via pull request.
2. **Incremental Commits:** Follow the Commit Message Convention (`feat:`, `chore:`, `fix:`, `docs:`) after completing each logical module.
3. **Environment Safety:** Never hardcode API keys or database passwords; always reference environment variables defined in `.env.example` or fetch keys dynamically from the PostgreSQL `providers` table.
4. **Python & Font Compliance:** Ensure all backend code targets **Python 3.14.6** async patterns and bundles Myanmar Unicode fonts (`NotoSansMyanmar` / `Padauk`) inside `backend/fonts/`.
5. **Phase Gates:** Implement phases in order (see §11); do not start a phase whose dependencies are unfinished. Run the verification checklist for a phase before declaring it done.

---

## 11. Delivery Phases (Draft — to be confirmed)

> Proposed breakdown for step-by-step build-out. To be reviewed and finalized with the user before implementation starts.

| Phase | Scope | Branch | Depends On | Rollback Point |
| :--- | :--- | :--- | :--- | :--- |
| **P0 — Repo & Docs** | PRD, README, `.gitignore`, `.env.example` | `docs/*` | — | Revert docs commit |
| **P1 — Docker & Database** | `docker-compose.yml`, PostgreSQL 16 volume + port expose, SQLAlchemy models & migrations, DBngin/TablePlus connectivity | `feat/docker-db` | P0 | `docker compose down -v` |
| **P2 — Provider Management API** | Providers CRUD, Test Connection, auto-model discovery, priority reorder | `feat/backend-engine` | P1 | Drop `providers` rows |
| **P3 — PDF Core Engine** | `pdf_extractor`, `pdf_builder` (HarfBuzz shaping + auto font-scaling), fonts bundling | `feat/backend-engine` | P1 | Revert engine commits |
| **P4 — Routing & Job Orchestration** | `router_engine` failover/round-robin, `translator_job` background worker, `translation_logs` audit | `feat/backend-engine` | P2, P3 | ✅ done — cancel marks rows `failed`, partial output discarded |
| **P5 — Frontend Dashboard** | Next.js scaffold, Navbar, Translate tab (upload/progress/preview/download), History tab, Settings tab, SSE client | `feat/frontend-ui` | P2–P4 (contract-first OK) | ✅ done — SSE bypasses Next proxy (30 s truncation), cancel via `status:cancelled` |
| **P6 — Hardening & Release** | End-to-end test book, NFR verification (<1 GB RAM), README Docker guide, release to `main` | `feat/hardening` | P5 | ✅ done — 150-page E2E 150→150 pages; peak RAM 267 MiB (fe+be+db) < 1 GB; clean-clone walkthrough passed; ruff + eslint clean |

### Verification Plan (per phase, minimal high-value)

- **P1:** `docker compose up` → tables visible in TablePlus; restart → data persists.
- **P2:** Integration tests: create/list/patch/delete provider; invalid key test returns error; keys masked in responses.
- **P3:** Golden-file test: sample English PDF → Myanmar PDF with same page count; screenshot/visual diff of 1–2 pages.
- **P4:** Simulated 429 (mock provider) → failover logged, job completes, `used_providers` snapshot correct.
- **P5:** Manual E2E: upload → progress events render → preview → download filename correct; History search/delete works.
- **P6:** Full 150-page run memory profile; README walkthrough executed from clean clone. ✅ verified 2026-12-06 — `docker stats` peak 267.0 MiB total (idle 256.5 MiB), output `book150_mm.pdf` 150/150 pages Myanmar; fresh clone → `cp .env.example .env` → `docker compose up -d --build` → all healthy, UI 200.

---

## 12. Assumptions & Open Decisions

| # | Item | Status |
| :--- | :--- | :--- |
| AS1 | `python:3.14.6-slim` Docker image availability — verify tag exists at build time; fall back to newest 3.14.x patch if absent | To verify in P1 |
| AS2 | PyMuPDF is AGPL-3.0 — acceptable for this local, personal self-hosted use; must be disclosed in README | Accepted |
| AS3 | Free-tier provider quotas are sufficient for full-book runs; users supply their own keys | Assumption |
| AS4 | Host VPN passes through Docker bridge DNS without extra proxy config | To verify in P2 (live Test Connection) |
| AS5 | Font files (Noto Sans Myanmar, Padauk) are OFL-licensed and may be bundled | **Verified 2026-12-05** — OFL texts bundled in `backend/fonts/OFL-*.txt` |
| D1 | Frontend framework | **Decided: Next.js (React)** — 2026-12-05 |
| D2 | Base branch workflow | **Decided: `develop` + feature branches via PR** — 2026-12-05 |
| D3 | ReportLab vs WeasyPrint as the final renderer (both listed in stack) | **Decided: neither — PyMuPDF/MuPDF HarfBuzz rendering** — 2026-12-05, verified by shaping spike (visual comparison) + engine tests; line-box model uses 1.5 em line height because the font's declared metrics span ~2.18 em |
| D4 | Resume behavior for `failed` jobs: auto-resume on restart vs manual "Resume" button | Decide in P4 (leaning manual button) |
