from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import select, update

from app.core.events import EventBus
from app.db import Database
from app.models import Task

logger = logging.getLogger(__name__)


class TaskContext:
    """Handle passed to task handlers for progress updates and cancellation."""

    def __init__(self, manager: TaskManager, task_id: str) -> None:
        self._manager = manager
        self.task_id = task_id

    @property
    def cancelled(self) -> bool:
        return self.task_id in self._manager._cancelled

    async def progress(self, current: int, total: int, message: str = "") -> None:
        await self._manager.update_progress(self.task_id, current, total, message)


TaskHandler = Callable[[TaskContext, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class _QueuedJob:
    task_id: str
    task_type: str
    payload: dict[str, Any]


class TaskManager:
    """In-process async task queue backed by SQLite Task records and SSE events."""

    def __init__(self, db: Database, event_bus: EventBus, max_workers: int = 4) -> None:
        self.db = db
        self.event_bus = event_bus
        self.max_workers = max(1, max_workers)
        self._queue: asyncio.Queue[_QueuedJob] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []
        self._handlers: dict[str, TaskHandler] = {}
        self._cancelled: set[str] = set()
        self._running = False

    def register(self, task_type: str, handler: TaskHandler) -> None:
        self._handlers[task_type] = handler

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._recover_orphans()
        for idx in range(self.max_workers):
            worker = asyncio.create_task(self._worker_loop(idx), name=f"miufy-worker-{idx}")
            self._workers.append(worker)

    async def stop(self) -> None:
        self._running = False
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()

    async def _recover_orphans(self) -> None:
        async with self.db.session_factory() as sess:
            await sess.execute(
                update(Task)
                .where(Task.status.in_(["queued", "running"]))
                .values(
                    status="failed",
                    error_message="Interrupted by server restart",
                    finished_at=time.time(),
                )
            )
            await sess.commit()

    async def enqueue(
        self,
        task_type: str,
        payload: Optional[dict[str, Any]] = None,
        message: str = "",
    ) -> str:
        if task_type not in self._handlers:
            raise ValueError(f"Unknown task type: {task_type}")
        task_id = uuid.uuid4().hex
        data = payload or {}
        now = time.time()
        async with self.db.session_factory() as sess:
            sess.add(
                Task(
                    id=task_id,
                    type=task_type,
                    status="queued",
                    message=message or f"Queued {task_type}",
                    payload_json=json.dumps(data, ensure_ascii=False),
                    created_at=now,
                )
            )
            await sess.commit()
        await self._queue.put(_QueuedJob(task_id=task_id, task_type=task_type, payload=data))
        await self.event_bus.publish(
            "task_update",
            {"id": task_id, "type": task_type, "status": "queued", "message": message},
        )
        return task_id

    async def cancel(self, task_id: str) -> bool:
        self._cancelled.add(task_id)
        async with self.db.session_factory() as sess:
            task = await sess.get(Task, task_id)
            if task is None:
                return False
            if task.status in ("succeeded", "failed", "cancelled"):
                return False
            if task.status == "queued":
                task.status = "cancelled"
                task.finished_at = time.time()
                task.message = "Cancelled"
                await sess.commit()
                await self.event_bus.publish(
                    "task_update",
                    {"id": task_id, "type": task.type, "status": "cancelled", "message": "Cancelled"},
                )
            return True

    async def update_progress(self, task_id: str, current: int, total: int, message: str = "") -> None:
        async with self.db.session_factory() as sess:
            task = await sess.get(Task, task_id)
            if task is None:
                return
            task.progress_current = current
            task.progress_total = total
            if message:
                task.message = message
            task_type = task.type
            await sess.commit()
        await self.event_bus.publish(
            "task_update",
            {
                "id": task_id,
                "type": task_type,
                "status": "running",
                "progress_current": current,
                "progress_total": total,
                "message": message,
            },
        )

    async def _worker_loop(self, worker_idx: int) -> None:
        while self._running:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break

            try:
                await self._execute_job(job)
            except Exception:
                logger.exception("Worker %s crashed on task %s", worker_idx, job.task_id)
            finally:
                self._cancelled.discard(job.task_id)
                self._queue.task_done()

    async def _execute_job(self, job: _QueuedJob) -> None:
        if job.task_id in self._cancelled:
            return

        async with self.db.session_factory() as sess:
            task = await sess.get(Task, job.task_id)
            if task is None or task.status == "cancelled":
                return
            task.status = "running"
            task.started_at = time.time()
            await sess.commit()

        await self.event_bus.publish(
            "task_update",
            {"id": job.task_id, "type": job.task_type, "status": "running"},
        )

        handler = self._handlers[job.task_type]
        ctx = TaskContext(self, job.task_id)
        try:
            summary = await handler(ctx, job.payload)
            final_status = "cancelled" if ctx.cancelled else "succeeded"
            async with self.db.session_factory() as sess:
                task = await sess.get(Task, job.task_id)
                if task is not None:
                    task.status = final_status
                    task.result_summary_json = json.dumps(summary or {}, ensure_ascii=False)
                    if task.progress_total > 0 and final_status == "succeeded":
                        task.progress_current = task.progress_total
                    task.finished_at = time.time()
                    await sess.commit()
            await self.event_bus.publish(
                "task_update",
                {
                    "id": job.task_id,
                    "type": job.task_type,
                    "status": final_status,
                    "result_summary": summary or {},
                },
            )
        except asyncio.CancelledError:
            async with self.db.session_factory() as sess:
                task = await sess.get(Task, job.task_id)
                if task is not None:
                    task.status = "cancelled"
                    task.finished_at = time.time()
                    await sess.commit()
            raise
        except Exception as exc:
            logger.exception("Task %s (%s) failed", job.task_id, job.task_type)
            async with self.db.session_factory() as sess:
                task = await sess.get(Task, job.task_id)
                if task is not None:
                    task.status = "failed"
                    task.error_message = str(exc)
                    task.finished_at = time.time()
                    await sess.commit()
            await self.event_bus.publish(
                "task_update",
                {
                    "id": job.task_id,
                    "type": job.task_type,
                    "status": "failed",
                    "error_message": str(exc),
                },
            )


async def list_tasks_snapshot(db: Database, limit: int = 50) -> list[Task]:
    async with db.session_factory() as sess:
        result = await sess.execute(select(Task).order_by(Task.created_at.desc()).limit(limit))
        return list(result.scalars().all())
