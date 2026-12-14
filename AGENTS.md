# AGENTS.md — Miufy

Miufy (`miufy`) is a self-hosted, single-container Docker online music tag scraper and library organizer (inspired by `xhongc/music-tag-web` V1). Full architecture details live in [docs/DESIGN.md](docs/DESIGN.md).

## Scope & Non-Goals

- **Focus**: Tag read/write, multi-source scraping (NetEase, QQ, Kugou, iTunes, MusicBrainz, LRCLIB), hybrid watcher/organizer, acoustic fingerprinting (`fpcalc` + AcoustID), OpenCC/regex cleaning with Dry-Run Diff, case-sensitive folder merge, snapshots/rollback, quarantine trash, mini preview player, FFmpeg/CUE toolbox, NCM decrypt, manual-review LLM-assisted scraping, and 3D deduplication.
- **Non-Goals**: No Subsonic/OpenSubsonic streaming server, no Navidrome/Jellyfin API/Webhook coupling, no music downloader, no multi-tenant auth.

## Repository Map

- `backend/` — Python 3.12+ / FastAPI / SQLAlchemy asyncio / SQLite (WAL) / Alembic / `mutagen` / `pillow` / `watchdog` / `opencc` (`app/api`, `app/core`, `app/engines`, `app/models`, `app/schemas`, `app/services`, `tests`).
- `frontend/` — Vue 3 / TypeScript / Vite / Tailwind CSS v4 / Naive UI / Pinia (`src/api`, `src/components`, `src/layouts`, `src/router`, `src/stores`, `src/views`, `public/favicon.svg`).
- `docker/` — Multi-stage `Dockerfile`, `docker-compose.yml`, `entrypoint.sh`, `.env.example`.
- `docs/DESIGN.md` — Full architecture and library specification.

## Local Development & Verification

This workspace runs on **Windows PowerShell 5.1** (use `;` and check `$LASTEXITCODE`, never `&&` or `||`).

- **Backend tests**:
  ```powershell
  cd backend
  .\.venv\Scripts\pytest.exe -v
  ```
- **Frontend typecheck & build**:
  ```powershell
  cd frontend
  npm run typecheck
  npm run build
  ```

## Core Engineering Invariants

1. **Path Security**: Every backend file path from user/API input must pass `backend/app/core/path_guard.py` (`resolve_safe_path`). Reject `../` and symlink escapes.
2. **Reversibility First**:
   - Destructive deletes, dedup quarantine, CUE sources, and NCM originals go to `/data/trash` by default.
   - Tag modifications record metadata snapshots + cover hashes under `/data/cover_cache` for rollback.
   - Batch cleaners (OpenCC, regex) enforce Dry-Run Diff previews.
   - LLM-assisted scraping is **manual-trigger + human-review only** (never silently overwrite files).
3. **Music Library Conventions**:
   - Default organize template: `{artist}/{album}/{artist} - {title}.{ext}`.
   - Dual-write embedded + external `{artist} - {title}.lrc` lyrics, and `cover.jpg` + `album.jpg`.
   - Respect exclude rules (`attachments`, `_cleanup_report`, `@eaDir`, `#recycle`, `.miufy_trash`, dotfiles, temp files).
   - Reuse existing case-insensitive artist folders on Linux (`Beyond` vs `BEYOND`).
4. **Auth & Secrets**:
   - Never hardcode or log secrets/API keys/cookies; mask sensitive fields when returning config to the frontend.
   - Keep password-manager `autocomplete`/`name`/`id` attributes on `LoginView.vue` and `SetupView.vue`; keep `autocomplete="off"` on scraper cookie inputs.
   - Honor `MIUFY_BASE_PATH` on the backend and `import.meta.env.BASE_URL` on the frontend.
5. **Branding & Themes**:
   - **Single fixed, theme-independent brand icon**: `frontend/public/favicon.svg` (vinyl + amber metadata tag). Reuse it via `frontend/src/components/MiufyLogo.vue`; do **not** tie the app icon to UI themes since themes may change.
   - UI theme presets live in `frontend/src/stores/theme.ts` and `frontend/src/style.css`.
   - UI icons are imported centrally via `frontend/src/components/icons.ts` (`lucide-vue-next`).
6. **Docker & Line Endings**:
   - `docker/entrypoint.sh` must stay Unix LF.
   - Keep `com.centurylinklabs.watchtower.enable=false` on the `miufy` service.
   - Only `chown` `/data` in `entrypoint.sh`; never recursively `chown /music`.

## Docker & Release

- **Prebuilt multi-arch GHCR image**: `ghcr.io/wazeus/miufy:latest` (`linux/amd64`, `linux/arm64`), built and published automatically by `.github/workflows/docker-publish.yml` on `push main`, `v*` tags, or `workflow_dispatch` (after backend `pytest` + frontend `typecheck`/`build` pass).
- **Compose template**: `docker/docker-compose.yml` + `docker/.env.example`.
- **Local-only ops notes**: Personal/machine-specific deployment scripts and notes belong in gitignored `scripts/` and `AGENTS.local.md`.

## Commit Convention

Use conventional commits matching git history: `feat(ui): ...`, `fix(ui): ...`, `feat(backend): ...`, `chore: ...`.
