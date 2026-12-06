# Thi Kha

**English PDF books → Myanmar Unicode PDFs, layout preserved, powered by free AI APIs.**

Thi Kha is a local, self-hosted web application that translates text-based English PDF books directly into Burmese while keeping the original page structure, images, headings, and tables intact. It routes translation across your own free AI provider keys (Google AI Studio, Groq, OpenRouter, Cloudflare Workers AI, …) with automatic failover when a key hits a rate limit.

## Features (MVP)

- **Layout-preserving translation** — bounding boxes, fonts, images, and vectors extracted via PyMuPDF; Myanmar text rendered with HarfBuzz shaping and auto font-scaling.
- **Font choice** — pick the output font after dropping your PDF: **Noto Sans Myanmar** or **Padauk** (both bundled, SIL OFL).
- **Multi-provider routing** — add API keys in Settings; automatic model discovery, priority ordering, round-robin, and seamless 429 failover mid-book.
- **Live progress** — page-by-page SSE progress stream, active-provider badge, failover event log.
- **Built-in preview** — read the translated Myanmar PDF inside the app; download as `[Original_File_Name]_mm.pdf`.
- **History** — every translation persisted in PostgreSQL with preview, re-download, and delete.

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| Containers | Docker & Docker Compose |
| Backend | Python 3.14 · FastAPI · Uvicorn (async + SSE) |
| PDF engine | PyMuPDF · uharfbuzz · ReportLab / WeasyPrint |
| Frontend | Next.js (React) · TypeScript · Tailwind CSS |
| Database | PostgreSQL 16 (host port exposed for DBngin / TablePlus) |

## Project Status

Implementation follows the phased plan in [`docs/PRD.md`](docs/PRD.md) §11:

| Phase | Scope | Status |
| :--- | :--- | :--- |
| P0 | Repo & docs (PRD, README, `.env.example`) | ✅ done |
| P1 | Docker Compose + PostgreSQL 16 + SQLAlchemy models | ✅ done |
| P2 | Provider management API (CRUD, test, model discovery) | ✅ done |
| P3 | PDF core engine (extractor, Myanmar renderer, fonts) | ✅ done |
| P4 | Routing failover + background translation job | ✅ done |
| P5 | Next.js dashboard (Translate / History / Settings) | ✅ done |
| P6 | Hardening, NFR verification, release | ✅ done |

## Getting Started (Docker)

### Requirements

- Docker Desktop (or Docker Engine with Compose v2) running
- Free loopback ports: `3000` (UI), `8000` (API), `5432` (PostgreSQL) — all
  bound to `127.0.0.1` only; the app is never exposed to the LAN

### 1. Clone and configure

```bash
git clone https://github.com/qjoy-2462006/thi-kha.git
cd thi-kha
cp .env.example .env   # edit ports/passwords if needed (never commit .env)
```

### 2. Build and start

```bash
docker compose up -d --build
```

First build takes a few minutes. Check status:

```bash
docker compose ps          # db + backend report healthy
docker compose logs -f backend
```

### 3. Open the app

Browse to **http://localhost:3000** — the Navbar badge shows **Ready** once
the database and network are up *and at least one provider is active* (it
shows *Degraded* on first run, before you add a provider).

### 4. Add an AI provider (first run)

**Settings → add provider**: a display name (e.g. `Groq`), your API key, and an
optional Base URL for OpenAI-compatible gateways. Press **Test** to verify
latency and discover models, then **Save**.

- Keys are stored only in the local PostgreSQL `providers` table — never in
  git, `.env`, or the browser.
- Supported: Google AI Studio, Groq, OpenRouter, Cloudflare Workers AI, or any
  OpenAI-compatible endpoint via Base URL.

### 5. Translate a book

**Translate** tab → drop a text-based English PDF (≤ 100 MB) → choose a page
range → **Start Translation** → watch live page-by-page progress and failover
events → preview the Myanmar PDF in-app → **Download** as
`[Original_Name]_mm.pdf`. Every run is kept in **History**.

## Common Commands

| Task | Command |
| :--- | :--- |
| Build & start everything | `docker compose up -d --build` |
| Backend logs | `docker compose logs -f backend` |
| Stop (data persists) | `docker compose down` |
| Backend tests | `docker compose run --no-TTY --rm backend pytest -q` |
| Backend lint | `docker compose run --no-TTY --rm backend ruff check .` |
| Frontend lint / type-check / build | `cd frontend && npm ci && npm run lint && npm run typecheck && npm run build` |
| Reset all data (destructive) | `docker compose down` then delete `./data` |

## Data & Persistence

- `./data/postgres` — PostgreSQL data (providers, history, logs)
- `./data/pdfs` — uploaded and translated PDFs
- Both survive `docker compose down` / restarts; back up by copying `./data`.
- Inspect the database with DBngin / TablePlus at `localhost:5432`
  (credentials from `.env`).

## Git Workflow

- `develop` — integration branch; all changes arrive via pull requests from `feature/*` branches.
- `main` — stable release branch.
- Commit convention: `feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`.
- Never commit `.env`, `data/`, PDFs, or API keys. Keys live only in the local PostgreSQL `providers` table.

## Legal Notes

- **PyMuPDF is AGPL-3.0.** This project is intended for local, personal, self-hosted use; distributing it as a hosted service would require complying with the AGPL.
- Bundled fonts (Noto Sans Myanmar, Padauk) are under the SIL Open Font License.
