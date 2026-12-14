from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver

from app.config import AppConfig
from app.core.events import EventBus
from app.db import Database
from app.engines.organizer import Organizer, PathConflictError
from app.engines.scanner import LibraryScanner, is_excluded_path
from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.scraper.registry import ScraperEngine
from app.engines.tag_engine import (
    AUDIO_EXTENSIONS,
    TagEngine,
    TrackMetadata,
    format_artists,
    parse_filename_clues,
    primary_artist,
)
from app.models import ReviewItem, Track
from app.services.settings_service import RuntimeSettings, load_settings

logger = logging.getLogger(__name__)


def candidate_to_metadata(cand: ScrapedCandidate) -> TrackMetadata:
    return TrackMetadata(
        title=cand.title,
        artist=format_artists(cand.artists) if cand.artists else format_artists(cand.artist),
        album=cand.album,
        album_artist=cand.album_artist or (cand.artists[0] if cand.artists else primary_artist(cand.artist)),
        date=cand.date or cand.year,
        year=cand.year,
        track_number=cand.track_number,
        track_total=cand.track_total,
        disc_number=cand.disc_number,
        disc_total=cand.disc_total,
        genre=cand.genre,
        lyrics=cand.lyrics_merged or cand.lyrics_original,
        isrc=cand.isrc,
        musicbrainz_recording_id=cand.musicbrainz_recording_id,
    )


class _AudioWatchHandler(FileSystemEventHandler):
    def __init__(self, watcher: HybridWatcher, root: Path) -> None:
        self.watcher = watcher
        self.root = root

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.watcher.notify_path_threadsafe(Path(str(event.src_path)), self.root)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory and getattr(event, "dest_path", None):
            self.watcher.notify_path_threadsafe(Path(str(event.dest_path)), self.root)


class HybridWatcher:
    """Hybrid watchdog + polling watcher with write-stabilization debounce and confidence routing."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        event_bus: EventBus,
        tag_engine: TagEngine,
        scraper: ScraperEngine,
        scanner: LibraryScanner,
        organizer: Organizer,
    ) -> None:
        self.db = db
        self.config = config
        self.event_bus = event_bus
        self.tag_engine = tag_engine
        self.scraper = scraper
        self.scanner = scanner
        self.organizer = organizer

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._observer: Optional[Observer] = None
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._suppressed: dict[str, float] = {}
        self._inflight_paths: set[str] = set()
        self._known_paths: set[str] = set()
        self._process_sem = asyncio.Semaphore(2)
        self._running = False
        self._watch_roots: list[Path] = []
        self._path_locks: dict[str, asyncio.Lock] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def watch_roots(self) -> list[str]:
        return [str(p) for p in self._watch_roots]

    def mark_known(self, path: Path) -> None:
        self._known_paths.add(str(path.resolve()))

    def suppress_path(self, path: Path, ttl_sec: float = 15.0) -> None:
        resolved_str = str(path.resolve())
        self._suppressed[resolved_str] = time.time() + ttl_sec
        self._known_paths.add(resolved_str)

    def _snapshot_music_baseline(self, settings: RuntimeSettings) -> int:
        music_root = self.config.music_path.resolve()
        if music_root not in {r.resolve() for r in self._watch_roots} or not music_root.exists():
            return 0
        count = 0
        exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
        for dirpath, dirnames, filenames in os.walk(music_root):
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d.lower() not in exclude_dirs_lower
            ]
            dp = Path(dirpath)
            for fname in filenames:
                fpath = dp / fname
                if fpath.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                if is_excluded_path(fpath, music_root, settings):
                    continue
                self._known_paths.add(str(fpath.resolve()))
                count += 1
        logger.info("Watcher recorded %d pre-existing baseline tracks in %s", count, music_root)
        return count

    def _is_suppressed(self, path: Path) -> bool:
        key = str(path.resolve())
        exp = self._suppressed.get(key)
        if exp is None:
            return False
        if time.time() > exp:
            self._suppressed.pop(key, None)
            return False
        return True

    def notify_path_threadsafe(self, path: Path, root: Path) -> None:
        if not self._loop or self._loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self.schedule_file(path, root), self._loop)

    async def start(self, settings: Optional[RuntimeSettings] = None) -> None:
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        cfg = settings or await load_settings(self.db)
        if not cfg.watcher_enabled:
            logger.info("Watcher disabled by settings")
            return

        roots: list[Path] = []
        if cfg.watch_music_root and self.config.music_path.exists():
            roots.append(self.config.music_path)
        if self.config.inbox_path and self.config.inbox_path.exists():
            if self.config.inbox_path not in roots:
                roots.append(self.config.inbox_path)
        for extra in cfg.extra_watch_dirs:
            ep = Path(extra).resolve()
            if ep.exists() and ep not in roots:
                roots.append(ep)

        self._watch_roots = roots
        if not roots:
            return

        await asyncio.to_thread(self._snapshot_music_baseline, cfg)

        try:
            obs = Observer()
            for r in roots:
                obs.schedule(_AudioWatchHandler(self, r), str(r), recursive=True)
            obs.start()
            self._observer = obs
        except Exception as exc:
            logger.warning("Native watchdog observer failed (%s), falling back to PollingObserver", exc)
            obs = PollingObserver(timeout=5.0)
            for r in roots:
                obs.schedule(_AudioWatchHandler(self, r), str(r), recursive=True)
            obs.start()
            self._observer = obs

        self._running = True
        self._poll_task = asyncio.create_task(self._poll_loop(), name="miufy-watcher-poll")
        await self.event_bus.publish("watcher_status", {"running": True, "roots": self.watch_roots})

    async def stop(self) -> None:
        self._running = False
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None

        for t in list(self._pending_tasks):
            t.cancel()
        if self._pending_tasks:
            await asyncio.gather(*self._pending_tasks, return_exceptions=True)
        self._pending_tasks.clear()

        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5.0)
            self._observer = None
        await self.event_bus.publish("watcher_status", {"running": False, "roots": []})

    async def restart(self, settings: Optional[RuntimeSettings] = None) -> None:
        await self.stop()
        await self.start(settings=settings)

    async def _poll_loop(self) -> None:
        while self._running:
            settings = await load_settings(self.db)
            interval = max(10, settings.watcher_poll_interval_sec)
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break
            if not self._running or not settings.watcher_enabled:
                continue
            try:
                await self._poll_once(settings)
            except Exception:
                logger.exception("Watcher fallback poll failed")

    def _collect_poll_candidates(self, settings: RuntimeSettings) -> list[tuple[Path, Path]]:
        candidates: list[tuple[Path, Path]] = []
        exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
        for root in list(self._watch_roots):
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames if not d.startswith(".") and d.lower() not in exclude_dirs_lower
                ]
                dp = Path(dirpath)
                for fname in filenames:
                    fpath = dp / fname
                    if fpath.suffix.lower() not in AUDIO_EXTENSIONS:
                        continue
                    if is_excluded_path(fpath, root, settings):
                        continue
                    if self._is_suppressed(fpath):
                        continue
                    if str(fpath.resolve()) in self._known_paths:
                        continue
                    candidates.append((fpath, root))
        return candidates

    async def _poll_once(self, settings: RuntimeSettings) -> None:
        candidates = await asyncio.to_thread(self._collect_poll_candidates, settings)
        for fpath, root in candidates:
            await self.schedule_file(fpath, root)

    async def schedule_file(self, path: Path, root: Path) -> None:
        resolved = path.resolve()
        if resolved.suffix.lower() not in AUDIO_EXTENSIONS:
            return
        if self._is_suppressed(resolved):
            return
        key = str(resolved)
        if key in self._known_paths:
            return
        settings = await load_settings(self.db)
        if is_excluded_path(resolved, root, settings):
            return

        if key in self._inflight_paths:
            return
        self._known_paths.add(key)
        self._inflight_paths.add(key)

        task = asyncio.create_task(self._handle_file_safe(resolved, root))
        self._pending_tasks.add(task)
        task.add_done_callback(lambda t: (self._pending_tasks.discard(t), self._inflight_paths.discard(key)))

    async def _wait_for_stability(self, path: Path, debounce_sec: float) -> bool:
        if debounce_sec <= 0:
            return path.is_file()
        try:
            prev_stat = path.stat()
        except OSError:
            return False
        deadline = time.monotonic() + max(debounce_sec * 4, 10.0)
        stable_since = time.monotonic()
        step = min(1.0, max(0.1, debounce_sec / 4.0))

        while time.monotonic() < deadline:
            await asyncio.sleep(step)
            if not path.is_file():
                return False
            try:
                cur_stat = path.stat()
            except OSError:
                return False
            if cur_stat.st_size == prev_stat.st_size and cur_stat.st_mtime_ns == prev_stat.st_mtime_ns:
                if (time.monotonic() - stable_since) >= debounce_sec:
                    return True
            else:
                prev_stat = cur_stat
                stable_since = time.monotonic()
        return False

    async def _handle_file_safe(self, path: Path, root: Path) -> None:
        lock = self._path_locks.setdefault(str(path), asyncio.Lock())
        async with lock:
            try:
                settings = await load_settings(self.db)
                stable = await self._wait_for_stability(path, settings.watcher_debounce_sec)
                if not stable or self._is_suppressed(path):
                    return
                async with self._process_sem:
                    await self.process_new_file(path, root, settings)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Watcher failed processing %s", path)

    async def process_new_file(
        self,
        path: Path,
        root: Path,
        settings: Optional[RuntimeSettings] = None,
    ) -> str:
        """Process a newly discovered audio file.

        Returns outcome: 'skipped', 'auto_organized', or 'review'.
        """
        cfg = settings or await load_settings(self.db)
        resolved = path.resolve()
        if not resolved.is_file() or is_excluded_path(resolved, root, cfg):
            return "skipped"

        # Check DB idempotency
        async with self.db.session_factory() as sess:
            res = await sess.execute(select(Track).where(Track.path == str(resolved)))
            existing = res.scalar_one_or_none()
            if existing is not None and existing.scrape_status in ("auto_done", "manual", "review"):
                stat = resolved.stat()
                if existing.file_size == stat.st_size and existing.mtime_ns == stat.st_mtime_ns:
                    return "skipped"

        track = await self.scanner.index_single_file(resolved, root)
        if track is None:
            return "skipped"

        # Build query from existing tags with filename clue fallback
        clues = parse_filename_clues(resolved)
        query = SearchQuery(
            title=track.title or clues.title,
            artist=track.artist or clues.artist,
            album=track.album or clues.album,
            duration_ms=track.duration_ms,
            isrc=track.isrc,
            musicbrainz_recording_id=track.musicbrainz_recording_id,
        )

        scrape_res = await self.scraper.search(query, cfg, fetch_lyrics=True)

        if scrape_res.best is None:
            await self._create_review_item(
                track.id,
                str(resolved),
                reason="no_match",
                best_score=0.0,
                candidates=[],
                note="未找到匹配的在线元数据",
            )
            return "review"

        if scrape_res.ambiguous or scrape_res.best_score < cfg.confidence_threshold:
            reason = "ambiguous" if scrape_res.ambiguous else "low_score"
            await self._create_review_item(
                track.id,
                str(resolved),
                reason=reason,
                best_score=scrape_res.best_score,
                candidates=scrape_res.candidates[:8],
                note=f"最高分 {scrape_res.best_score:.1f}（阈值 {cfg.confidence_threshold}）",
            )
            return "review"

        best = scrape_res.best
        cover_bytes = await self.scraper.download_cover(best.cover_url, cfg, preferred_provider=best.provider)
        artist_img_bytes = None
        if cfg.write_artist_images and (best.artist or best.album_artist):
            artist_img_bytes = await self.scraper.fetch_artist_image(
                best.album_artist or (best.artists[0] if best.artists else best.artist),
                cfg,
            )

        try:
            org_res = await self.organizer.organize_track(
                track_id=track.id,
                settings=cfg,
                updates=candidate_to_metadata(best),
                cover_bytes=cover_bytes,
                artist_image_bytes=artist_img_bytes,
                mode=cfg.auto_write_mode,
                move_file=True,
                scrape_status="auto_done",
                suppress_fn=self.suppress_path,
            )
            self.mark_known(Path(org_res.new_path))
            await self.event_bus.publish(
                "file_organized",
                {
                    "track_id": track.id,
                    "old_path": org_res.old_path,
                    "new_path": org_res.new_path,
                    "score": scrape_res.best_score,
                },
            )
            return "auto_organized"
        except PathConflictError as exc:
            await self._create_review_item(
                track.id,
                str(resolved),
                reason="path_conflict",
                best_score=scrape_res.best_score,
                candidates=[best, *[c for c in scrape_res.candidates[:5] if c.source_id != best.source_id]],
                note=str(exc),
            )
            return "review"

    async def _create_review_item(
        self,
        track_id: str,
        source_path: str,
        reason: str,
        best_score: float,
        candidates: list[ScrapedCandidate],
        note: str = "",
    ) -> ReviewItem:
        async with self.db.session_factory() as sess:
            t = await sess.get(Track, track_id)
            if t is not None:
                t.scrape_status = "review"
            item = ReviewItem(
                track_id=track_id,
                source_path=source_path,
                reason=reason,
                best_score=best_score,
                candidates_json=json.dumps([c.to_dict() for c in candidates], ensure_ascii=False),
                note=note,
                status="open",
                created_at=time.time(),
            )
            sess.add(item)
            await sess.commit()
            await sess.refresh(item)

        await self.event_bus.publish(
            "review_added",
            {
                "id": item.id,
                "track_id": track_id,
                "source_path": source_path,
                "reason": reason,
                "best_score": best_score,
            },
        )
        return item
