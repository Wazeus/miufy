from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import (
    auth,
    clean,
    covers,
    dedup,
    events,
    ffmpeg,
    files,
    fingerprint,
    health,
    history,
    ncm,
    netease_playlist,
    organize,
    reviews,
    scrape,
    settings,
    tasks,
    tracks,
    trash,
)
from app.config import AppConfig
from app.core.auth import LoginRateLimiter, bootstrap_admin_from_env, load_or_create_jwt_secret
from app.core.events import EventBus
from app.core.queue import TaskContext, TaskManager
from app.db import Database
from app.engines.cleaner import LibraryCleaner
from app.engines.cover_optimizer import CoverOptimizerEngine
from app.engines.dedup import DedupEngine
from app.engines.ffmpeg_tools import FFmpegTools
from app.engines.fingerprint import FingerprintEngine
from app.engines.llm_scraper import LlmScraper
from app.engines.ncm_engine import NcmService
from app.engines.netease_playlist import NetEasePlaylistEngine
from app.engines.organizer import Organizer, PathConflictError
from app.engines.scanner import LibraryScanner
from app.engines.scraper.base import SearchQuery
from app.engines.scraper.registry import ScraperEngine
from app.engines.tag_engine import TagEngine, parse_filename_clues
from app.engines.watcher import HybridWatcher, candidate_to_metadata
from app.models import ReviewItem, Track
from app.services.history_service import HistoryService
from app.services.settings_service import load_settings
from app.services.trash_service import TrashService

logger = logging.getLogger("miufy")


def _register_task_handlers(app: FastAPI) -> None:
    tm: TaskManager = app.state.task_manager
    db: Database = app.state.db
    scanner: LibraryScanner = app.state.scanner
    scraper: ScraperEngine = app.state.scraper
    organizer: Organizer = app.state.organizer
    watcher: HybridWatcher = app.state.watcher

    async def handle_scan(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        force = bool(payload.get("force", False))
        loop = asyncio.get_running_loop()

        def _cb(cur: int, tot: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(ctx.progress(cur, tot, msg), loop)

        summary = await scanner.scan_all(cfg, force=force, progress_cb=_cb)
        await app.state.event_bus.publish("library_updated", summary.to_dict())
        return summary.to_dict()

    async def handle_organize(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        track_ids: list[str] = list(payload.get("track_ids") or [])
        total = len(track_ids)
        moved = 0
        errors = 0

        for idx, tid in enumerate(track_ids, start=1):
            if ctx.cancelled:
                break
            try:
                res = await organizer.organize_track(
                    track_id=tid,
                    settings=cfg,
                    move_file=True,
                    batch_task_id=ctx.task_id,
                    scrape_status="manual",
                    suppress_fn=watcher.suppress_path,
                )
                if res.moved:
                    moved += 1
            except Exception as exc:
                errors += 1
                logger.warning("Organize failed for %s: %s", tid, exc)
            await ctx.progress(idx, total, f"整理进度 {idx}/{total}")

        summary = {"total": total, "moved": moved, "errors": errors}
        await app.state.event_bus.publish("library_updated", summary)
        return summary

    async def handle_scrape_batch(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        track_ids: list[str] = list(payload.get("track_ids") or [])
        mode = payload.get("mode") or cfg.auto_write_mode
        organize_after = bool(payload.get("organize_after", True))
        total = len(track_ids)
        applied = 0
        reviewed = 0
        errors = 0

        for idx, tid in enumerate(track_ids, start=1):
            if ctx.cancelled:
                break
            try:
                async with db.session_factory() as sess:
                    track = await sess.get(Track, tid)
                    if track is None:
                        continue
                    t_path = Path(track.path)
                    clues = parse_filename_clues(t_path)
                    query = SearchQuery(
                        title=track.title or clues.title,
                        artist=track.artist or clues.artist,
                        album=track.album or clues.album,
                        duration_ms=track.duration_ms,
                        isrc=track.isrc,
                        musicbrainz_recording_id=track.musicbrainz_recording_id,
                    )

                sres = await scraper.search(query, cfg, fetch_lyrics=True)
                if sres.best is None or sres.ambiguous or sres.best_score < cfg.confidence_threshold:
                    reason = (
                        "no_match"
                        if sres.best is None
                        else ("ambiguous" if sres.ambiguous else "low_score")
                    )
                    async with db.session_factory() as sess:
                        t = await sess.get(Track, tid)
                        if t is not None:
                            t.scrape_status = "review"
                        sess.add(
                            ReviewItem(
                                track_id=tid,
                                source_path=str(t_path),
                                reason=reason,
                                best_score=sres.best_score,
                                candidates_json=json.dumps([c.to_dict() for c in sres.candidates[:8]], ensure_ascii=False),
                                note=f"最高分 {sres.best_score:.1f}（阈值 {cfg.confidence_threshold}）",
                                status="open",
                                created_at=time.time(),
                            )
                        )
                        await sess.commit()
                    reviewed += 1
                else:
                    best = sres.best
                    cover_bytes = await scraper.download_cover(best.cover_url, cfg, preferred_provider=best.provider)
                    try:
                        await organizer.organize_track(
                            track_id=tid,
                            settings=cfg,
                            updates=candidate_to_metadata(best),
                            cover_bytes=cover_bytes,
                            mode=mode,
                            move_file=organize_after,
                            batch_task_id=ctx.task_id,
                            scrape_status="auto_done",
                            suppress_fn=watcher.suppress_path,
                        )
                        applied += 1
                    except PathConflictError as exc:
                        async with db.session_factory() as sess:
                            t = await sess.get(Track, tid)
                            if t is not None:
                                t.scrape_status = "review"
                            sess.add(
                                ReviewItem(
                                    track_id=tid,
                                    source_path=str(t_path),
                                    reason="path_conflict",
                                    best_score=sres.best_score,
                                    candidates_json=json.dumps([best.to_dict()], ensure_ascii=False),
                                    note=str(exc),
                                    status="open",
                                    created_at=time.time(),
                                )
                            )
                            await sess.commit()
                        reviewed += 1
            except Exception as exc:
                errors += 1
                logger.warning("Batch scrape failed for %s: %s", tid, exc)
            await ctx.progress(idx, total, f"刮削进度 {idx}/{total}")

        summary = {"total": total, "applied": applied, "reviewed": reviewed, "errors": errors}
        await app.state.event_bus.publish("library_updated", summary)
        return summary

    tm.register("scan", handle_scan)
    tm.register("organize", handle_organize)
    tm.register("scrape_batch", handle_scrape_batch)

    async def handle_fingerprint(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        fp_engine: FingerprintEngine = app.state.fingerprint_engine
        track_ids: list[str] = list(payload.get("track_ids") or [])
        enrich_cn = bool(payload.get("enrich_cn", True))
        auto_apply = bool(payload.get("auto_apply", False))
        total = len(track_ids)
        identified = 0
        applied = 0
        reviewed = 0
        errors = 0

        for idx, tid in enumerate(track_ids, start=1):
            if ctx.cancelled:
                break
            try:
                res = await fp_engine.identify_track(tid, cfg, enrich_cn=enrich_cn)
                best_dict = res.get("best")
                if not best_dict:
                    reviewed += 1
                    continue
                identified += 1
                from app.engines.scraper.base import ScrapedCandidate

                best = ScrapedCandidate.from_dict(best_dict)
                if auto_apply and best.score >= cfg.confidence_threshold:
                    cover_bytes = await scraper.download_cover(best.cover_url, cfg, preferred_provider=best.provider)
                    await organizer.organize_track(
                        track_id=tid,
                        settings=cfg,
                        updates=candidate_to_metadata(best),
                        cover_bytes=cover_bytes,
                        mode=cfg.auto_write_mode,
                        move_file=True,
                        batch_task_id=ctx.task_id,
                        scrape_status="auto_done",
                        suppress_fn=watcher.suppress_path,
                    )
                    applied += 1
                else:
                    async with db.session_factory() as sess:
                        t = await sess.get(Track, tid)
                        src_path = t.path if t else ""
                        if t is not None:
                            t.scrape_status = "review"
                        sess.add(
                            ReviewItem(
                                track_id=tid,
                                source_path=src_path,
                                reason="fingerprint_review",
                                best_score=best.score,
                                candidates_json=json.dumps(res.get("candidates") or [], ensure_ascii=False),
                                note=f"声纹识别候选（{best.score:.1f} 分）",
                                status="open",
                                created_at=time.time(),
                            )
                        )
                        await sess.commit()
                    reviewed += 1
            except Exception as exc:
                errors += 1
                logger.warning("Fingerprint failed for %s: %s", tid, exc)
            await ctx.progress(idx, total, f"声纹识别 {idx}/{total}")

        summary = {"total": total, "identified": identified, "applied": applied, "reviewed": reviewed, "errors": errors}
        await app.state.event_bus.publish("library_updated", summary)
        return summary

    async def handle_clean_opencc(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        cleaner: LibraryCleaner = app.state.cleaner
        res = await cleaner.execute_opencc(
            track_ids=payload.get("track_ids"),
            mode=str(payload.get("mode") or "t2s"),
            fields=payload.get("fields"),
            settings=cfg,
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
            skip_japanese=bool(payload.get("skip_japanese", True)),
        )
        await app.state.event_bus.publish("library_updated", res)
        return res

    async def handle_clean_regex(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        cleaner: LibraryCleaner = app.state.cleaner
        res = await cleaner.execute_regex(
            track_ids=payload.get("track_ids"),
            preset_ids=list(payload.get("preset_ids") or []),
            custom_pattern=str(payload.get("custom_pattern") or ""),
            custom_replacement=str(payload.get("custom_replacement") or ""),
            fields=payload.get("fields"),
            settings=cfg,
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
        )
        await app.state.event_bus.publish("library_updated", res)
        return res

    tm.register("fingerprint", handle_fingerprint)
    tm.register("clean_opencc", handle_clean_opencc)
    tm.register("clean_regex", handle_clean_regex)

    async def handle_cue_split(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        tools: FFmpegTools = app.state.ffmpeg_tools
        loop = asyncio.get_running_loop()

        def _cb(cur: int, tot: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(ctx.progress(cur, tot, msg), loop)

        res = await tools.split_cue_sheet(
            cue_path_str=str(payload["cue_path"]),
            settings=cfg,
            target_format=str(payload.get("target_format") or "flac"),
            trash_source=bool(payload.get("trash_source", True)),
            encoding_override=str(payload.get("encoding_override") or ""),
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
            progress_cb=_cb,
        )
        await app.state.event_bus.publish("library_updated", res)
        return res

    async def handle_transcode(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        tools: FFmpegTools = app.state.ffmpeg_tools
        loop = asyncio.get_running_loop()

        def _cb(cur: int, tot: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(ctx.progress(cur, tot, msg), loop)

        res = await tools.transcode_tracks(
            track_ids=list(payload.get("track_ids") or []),
            target_format=str(payload.get("target_format") or "flac"),
            settings=cfg,
            trash_source=bool(payload.get("trash_source", True)),
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
            progress_cb=_cb,
        )
        await app.state.event_bus.publish("library_updated", res)
        return res

    async def handle_dedup(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        engine: DedupEngine = app.state.dedup_engine
        loop = asyncio.get_running_loop()

        def _cb(cur: int, tot: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(ctx.progress(cur, tot, msg), loop)

        res = await engine.scan(
            modes=list(payload.get("modes") or ["hash", "metadata"]),
            extract_missing_fp=bool(payload.get("extract_missing_fp", False)),
            progress_cb=_cb,
        )
        await app.state.event_bus.publish("dedup_updated", {"group_count": res["group_count"]})
        return {
            "scanned_tracks": res["scanned_tracks"],
            "group_count": res["group_count"],
            "total_reclaimable_bytes": res["total_reclaimable_bytes"],
        }

    async def handle_ncm_decrypt(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        svc: NcmService = app.state.ncm_service
        loop = asyncio.get_running_loop()

        def _cb(cur: int, tot: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(ctx.progress(cur, tot, msg), loop)

        res = await svc.decrypt_library_ncm(
            paths=list(payload.get("paths") or []),
            settings=cfg,
            auto_mp3=bool(payload.get("auto_mp3", False)),
            trash_source=bool(payload.get("trash_source", True)),
            organize=bool(payload.get("organize", False)),
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
            progress_cb=_cb,
        )
        await app.state.event_bus.publish("library_updated", res)
        return res

    async def handle_netease_playlist_scan(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await load_settings(db)
        engine: NetEasePlaylistEngine = app.state.netease_playlist_engine
        report = await engine.scan(
            cfg,
            scope=str(payload.get("scope") or "all"),
            track_ids=payload.get("track_ids"),
            folder=str(payload.get("folder") or ""),
            quality_filter=str(payload.get("quality_filter") or "all"),
            min_score=float(payload.get("min_score") or 80.0),
            force_refresh=bool(payload.get("force_refresh", False)),
            progress_cb=ctx.progress,
            cancel_check=lambda: ctx.cancelled,
        )
        summary = {
            "scanned_tracks": report["scanned_tracks"],
            "matched_count": report["matched_count"],
            "upgradeable_count": report["upgradeable_count"],
            "no_copyright_count": report["no_copyright_count"],
            "not_found_count": report["not_found_count"],
            "partial": report["partial"],
        }
        await app.state.event_bus.publish("netease_playlist_updated", summary)
        return summary

    async def handle_dedup_quarantine(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        engine: DedupEngine = app.state.dedup_engine
        res = await engine.quarantine_tracks(
            track_ids=list(payload.get("track_ids") or []),
            suppress_fn=watcher.suppress_path,
            inherit_metadata=bool(payload.get("inherit_metadata", True)),
            inherit_mode=str(payload.get("inherit_mode") or "fill_missing"),
            batch_task_id=ctx.task_id,
            progress_cb=ctx.progress,
            cancel_check=lambda: ctx.cancelled,
        )
        summary = {
            "quarantined": res["quarantined"],
            "freed_bytes": res["freed_bytes"],
            "metadata_inherited": res["metadata_inherited"],
            "error_count": len(res["errors"]),
            "cancelled": res.get("cancelled", False),
        }
        await app.state.event_bus.publish("library_updated", summary)
        await app.state.event_bus.publish("dedup_updated", summary)
        return summary

    async def handle_cover_scan(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        engine: CoverOptimizerEngine = app.state.cover_optimizer
        report = await engine.scan(
            scope=str(payload.get("scope") or "all"),
            track_ids=payload.get("track_ids"),
            max_side=int(payload.get("max_side") or 1200),
            max_size_kb=int(payload.get("max_size_kb") or 500),
            quality=int(payload.get("quality") or 88),
            convert_non_jpeg=bool(payload.get("convert_non_jpeg", True)),
            progress_cb=ctx.progress,
            cancel_check=lambda: ctx.cancelled,
        )
        summary = {
            "scanned_tracks": report["scanned_tracks"],
            "with_cover_count": report["with_cover_count"],
            "affected_count": report["affected_count"],
            "total_cover_bytes": report["total_cover_bytes"],
            "partial": report["partial"],
        }
        await app.state.event_bus.publish("cover_optimize_updated", summary)
        return summary

    async def handle_cover_optimize(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        engine: CoverOptimizerEngine = app.state.cover_optimizer
        res = await engine.optimize_tracks(
            track_ids=list(payload.get("track_ids") or []),
            max_side=int(payload.get("max_side") or 1200),
            max_size_kb=int(payload.get("max_size_kb") or 500),
            quality=int(payload.get("quality") or 88),
            convert_non_jpeg=bool(payload.get("convert_non_jpeg", True)),
            sync_sidecar=bool(payload.get("sync_sidecar", True)),
            batch_task_id=ctx.task_id,
            suppress_fn=watcher.suppress_path,
            progress_cb=ctx.progress,
            cancel_check=lambda: ctx.cancelled,
        )
        summary = {
            "total": res["total"],
            "optimized": res["optimized"],
            "skipped": res["skipped"],
            "saved_cover_bytes": res["saved_cover_bytes"],
            "saved_file_bytes": res["saved_file_bytes"],
            "sidecars_updated": res["sidecars_updated"],
            "error_count": len(res["errors"]),
            "cancelled": res.get("cancelled", False),
        }
        await app.state.event_bus.publish("library_updated", summary)
        await app.state.event_bus.publish("cover_optimize_updated", summary)
        return summary

    tm.register("cue_split", handle_cue_split)
    tm.register("transcode", handle_transcode)
    tm.register("dedup", handle_dedup)
    tm.register("cover_scan", handle_cover_scan)
    tm.register("cover_optimize", handle_cover_optimize)
    tm.register("dedup_quarantine", handle_dedup_quarantine)
    tm.register("ncm_decrypt", handle_ncm_decrypt)
    tm.register("netease_playlist_scan", handle_netease_playlist_scan)


def _resolve_frontend_dist(config: AppConfig) -> Optional[Path]:
    if config.frontend_dist:
        p = Path(config.frontend_dist).resolve()
        if (p / "index.html").is_file():
            return p
    # Container default and local dev fallback
    candidates = [
        Path("/app/frontend/dist"),
        Path(__file__).resolve().parents[2] / "frontend" / "dist",
    ]
    for c in candidates:
        if (c / "index.html").is_file():
            return c
    return None


def create_app(config: Optional[AppConfig] = None, start_watcher: bool = True) -> FastAPI:
    cfg = config or AppConfig()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    base_path = cfg.normalized_base_path

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg.ensure_dirs()
        app.state.jwt_secret = load_or_create_jwt_secret(cfg.jwt_secret_path)
        db = app.state.db
        await db.init_schema()
        await bootstrap_admin_from_env(db, cfg)
        runtime_cfg = await load_settings(db)
        await app.state.task_manager.start()
        if start_watcher:
            await app.state.watcher.start(settings=runtime_cfg)
        logger.info("Miufy started on port %s (base_path=%r, auth_disabled=%s)", cfg.port, base_path, cfg.auth_disabled)
        try:
            yield
        finally:
            await app.state.watcher.stop()
            await app.state.task_manager.stop()
            await db.dispose()
            logger.info("Miufy stopped")

    app = FastAPI(
        title="Miufy",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=f"{base_path}/api/docs" if base_path else "/api/docs",
        openapi_url=f"{base_path}/api/openapi.json" if base_path else "/api/openapi.json",
    )

    # Wire dependencies on app.state
    db = Database(cfg.db_path)
    event_bus = EventBus()
    tag_engine = TagEngine(cover_cache_dir=cfg.cover_cache_path)
    scraper = ScraperEngine(db)
    llm_scraper = LlmScraper(scraper)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    watcher = HybridWatcher(db, cfg, event_bus, tag_engine, scraper, scanner, organizer)
    task_manager = TaskManager(db, event_bus, max_workers=cfg.max_task_workers)
    trash_service = TrashService(db, cfg, scanner)
    history_service = HistoryService(db, cfg, tag_engine, organizer)
    fingerprint_engine = FingerprintEngine(db, scraper)
    cleaner = LibraryCleaner(db, cfg, tag_engine, organizer, trash_service)
    ffmpeg_tools = FFmpegTools(db, cfg, tag_engine, scanner, trash_service)
    dedup_engine = DedupEngine(
        db,
        cfg,
        fingerprint_engine,
        trash_service,
        tag_engine=tag_engine,
        organizer=organizer,
    )
    ncm_service = NcmService(db, cfg, tag_engine, scanner, organizer, trash_service)
    netease_playlist_engine = NetEasePlaylistEngine(db, scraper)
    cover_optimizer = CoverOptimizerEngine(db, tag_engine, organizer)

    app.state.config = cfg
    app.state.db = db
    app.state.event_bus = event_bus
    app.state.tag_engine = tag_engine
    app.state.scraper = scraper
    app.state.llm_scraper = llm_scraper
    app.state.scanner = scanner
    app.state.organizer = organizer
    app.state.watcher = watcher
    app.state.task_manager = task_manager
    app.state.trash_service = trash_service
    app.state.history_service = history_service
    app.state.fingerprint_engine = fingerprint_engine
    app.state.cleaner = cleaner
    app.state.ffmpeg_tools = ffmpeg_tools
    app.state.dedup_engine = dedup_engine
    app.state.ncm_service = ncm_service
    app.state.netease_playlist_engine = netease_playlist_engine
    app.state.cover_optimizer = cover_optimizer
    app.state.jwt_secret = ""
    app.state.login_limiter = LoginRateLimiter()

    _register_task_handlers(app)

    api_prefix = f"{base_path}/api" if base_path else "/api"
    for mod in (
        health,
        auth,
        files,
        tracks,
        scrape,
        reviews,
        organize,
        clean,
        fingerprint,
        ffmpeg,
        dedup,
        covers,
        ncm,
        netease_playlist,
        history,
        trash,
        tasks,
        settings,
        events,
    ):
        app.include_router(mod.router, prefix=api_prefix)

    # Serve built Vue SPA if present
    dist_dir = _resolve_frontend_dist(cfg)
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            mount_path = f"{base_path}/assets" if base_path else "/assets"
            app.mount(mount_path, StaticFiles(directory=str(assets_dir)), name="assets")

        index_file = dist_dir / "index.html"

        @app.get(f"{base_path}/" if base_path else "/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(str(index_file))

        @app.get(
            f"{base_path}/{{full_path:path}}" if base_path else "/{full_path:path}",
            include_in_schema=False,
        )
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir.resolve())
                if candidate.is_file():
                    return FileResponse(str(candidate))
            except ValueError:
                pass
            return FileResponse(str(index_file))

    return app


app = create_app()
