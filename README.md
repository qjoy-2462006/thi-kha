# Thi Kha (သီချင်းခ)

**English PDF books → Myanmar Unicode PDFs, layout preserved, powered by free AI APIs.**

Thi Kha is a local, self-hosted web application that translates text-based English PDF books directly into Burmese while keeping the original page structure, images, headings, and tables intact. It routes translation across your own free AI provider keys (Google AI Studio, Groq, OpenRouter, Cloudflare Workers AI, …) with automatic failover when a key hits a rate limit.

## Features (MVP)

- **Layout-preserving translation** — bounding boxes, fonts, images, and vectors extracted via PyMuPDF; Myanmar text rendered with HarfBuzz shaping and auto font-scaling.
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
| P0 | Repo & docs (PRD, README, `.env.example`) | ✅ in progress |
| P1 | Docker Compose + PostgreSQL 16 + SQLAlchemy models | ⏳ pending |
| P2 | Provider management API (CRUD, test, model discovery) | ⏳ pending |
| P3 | PDF core engine (extractor, Myanmar renderer, fonts) | ⏳ pending |
| P4 | Routing failover + background translation job | ⏳ pending |
| P5 | Next.js dashboard (Translate / History / Settings) | ⏳ pending |
| P6 | Hardening, NFR verification, release | ⏳ pending |

## Getting Started

Runtime setup (Docker) lands with **P1**. Until then this repository contains documentation only:

- **Requirements document:** [`docs/PRD.md`](docs/PRD.md) — architecture, API contract, DB schema, acceptance criteria.
- **Environment template:** [`.env.example`](.env.example) — copy to `.env` before starting containers (never commit `.env`).

```bash
git clone https://github.com/qjoy-2462006/thi-kha.git
cd thi-kha
cp .env.example .env   # then edit values
```

## Git Workflow

- `develop` — integration branch; all changes arrive via pull requests from `feature/*` branches.
- `main` — stable release branch.
- Commit convention: `feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`.
- Never commit `.env`, `data/`, PDFs, or API keys. Keys live only in the local PostgreSQL `providers` table.

## Legal Notes

- **PyMuPDF is AGPL-3.0.** This project is intended for local, personal, self-hosted use; distributing it as a hosted service would require complying with the AGPL.
- Bundled fonts (Noto Sans Myanmar, Padauk) are under the SIL Open Font License.
