"""下载任务模型与异步并发队列。"""

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


logger = logging.getLogger(__name__)


class TaskStatus(str, Enum):
    """下载任务状态。"""

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class TaskCancelled(RuntimeError):
    """表示任务在安全检查点响应了取消请求。"""


class TaskBlocked(RuntimeError):
    """表示任务被内容黑名单阻止。"""


@dataclass
class DownloadTask:
    """记录一个活动下载任务。"""

    task_id: str
    user_id: str
    requester: str
    album_id: str
    event: Any
    created_at: str
    sequence: int
    status: TaskStatus = TaskStatus.QUEUED
    cancel_requested: bool = False
    started_at: str = ""
    finished_at: str = ""
    detail: str = ""


@dataclass(frozen=True)
class TaskSnapshot:
    """提供给状态命令的不可变任务快照。"""

    task_id: str
    album_id: str
    status: TaskStatus
    created_at: str
    queue_position: int | None


@dataclass(frozen=True)
class CancelResult:
    """记录一次取消请求的结果。"""

    task_id: str
    album_id: str
    status: TaskStatus


TaskProcessor = Callable[[DownloadTask], Awaitable[None]]
TaskFinishedCallback = Callable[[DownloadTask], Awaitable[None]]


class DownloadTaskQueue:
    """按提交顺序执行任务并限制全局并发数。"""

    def __init__(
        self,
        max_concurrent: int,
        processor: TaskProcessor,
        on_finished: TaskFinishedCallback,
    ) -> None:
        """保存队列配置与任务回调，工作协程按需启动。"""
        self.max_concurrent = max(1, int(max_concurrent))
        self.processor = processor
        self.on_finished = on_finished
        self._queue: asyncio.Queue[DownloadTask | None] = asyncio.Queue()
        self._tasks: dict[str, DownloadTask] = {}
        self._workers: list[asyncio.Task] = []
        self._lock = asyncio.Lock()
        self._started = False
        self._closed = False
        self._sequence = 0

    async def start(self) -> None:
        """按配置数量创建长期运行的工作协程。"""
        async with self._lock:
            if self._started:
                return
            if self._closed:
                raise RuntimeError("下载队列已关闭")
            self._started = True
            self._workers = [
                asyncio.create_task(self._worker(), name=f"jm-worker-{index}")
                for index in range(1, self.max_concurrent + 1)
            ]

    async def submit(
        self,
        user_id: str,
        requester: str,
        album_id: str,
        event: Any,
    ) -> DownloadTask:
        """创建任务并加入队列。"""
        await self.start()
        async with self._lock:
            if self._closed:
                raise RuntimeError("下载队列已关闭")
            self._sequence += 1
            task = DownloadTask(
                task_id=new_task_id(),
                user_id=user_id,
                requester=requester,
                album_id=album_id,
                event=event,
                created_at=_now_text(),
                sequence=self._sequence,
            )
            self._tasks[task.task_id] = task
            self._queue.put_nowait(task)
        return task

    async def get_user_tasks(self, user_id: str) -> list[TaskSnapshot]:
        """返回指定用户当前活动任务及实时队列位置。"""
        async with self._lock:
            queued_ids = [
                task.task_id
                for task in sorted(
                    self._tasks.values(),
                    key=lambda item: item.sequence,
                )
                if task.status == TaskStatus.QUEUED
            ]
            snapshots = []
            for task in sorted(
                self._tasks.values(),
                key=lambda item: item.sequence,
            ):
                if task.user_id != user_id:
                    continue
                position = None
                if task.status == TaskStatus.QUEUED:
                    position = queued_ids.index(task.task_id) + 1
                snapshots.append(
                    TaskSnapshot(
                        task_id=task.task_id,
                        album_id=task.album_id,
                        status=task.status,
                        created_at=task.created_at,
                        queue_position=position,
                    )
                )
            return snapshots

    async def cancel(
        self,
        user_id: str,
        task_id: str = "",
    ) -> CancelResult | None:
        """取消用户指定任务，未指定 ID 时选择该用户最新活动任务。"""
        finished_task = None
        async with self._lock:
            task = self._find_user_task(user_id, task_id)
            if task is None:
                return None

            task.cancel_requested = True
            if task.status == TaskStatus.QUEUED:
                task.status = TaskStatus.CANCELLED
                task.detail = "排队期间由用户取消"
                task.finished_at = _now_text()
                self._tasks.pop(task.task_id, None)
                finished_task = task
            elif task.status == TaskStatus.RUNNING:
                task.status = TaskStatus.CANCELLING

            result = CancelResult(task.task_id, task.album_id, task.status)

        if finished_task is not None:
            await self._notify_finished(finished_task)
        return result

    async def shutdown(self) -> None:
        """关闭队列，立即取消排队任务并让运行任务自然结束。"""
        queued_tasks = []
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            for task in list(self._tasks.values()):
                if task.status != TaskStatus.QUEUED:
                    continue
                task.cancel_requested = True
                task.status = TaskStatus.CANCELLED
                task.detail = "插件停止时取消排队任务"
                task.finished_at = _now_text()
                self._tasks.pop(task.task_id, None)
                queued_tasks.append(task)
            for _ in self._workers:
                self._queue.put_nowait(None)

        for task in queued_tasks:
            await self._notify_finished(task)

    def _find_user_task(self, user_id: str, task_id: str) -> DownloadTask | None:
        """查找用户指定任务，空 ID 时返回最新活动任务。"""
        if task_id:
            task = self._tasks.get(task_id)
            return task if task is not None and task.user_id == user_id else None

        candidates = [task for task in self._tasks.values() if task.user_id == user_id]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.sequence)

    async def _worker(self) -> None:
        """持续消费队列，并将任务结果归一化为终态。"""
        while True:
            task = await self._queue.get()
            try:
                if task is None:
                    return
                if not await self._mark_running(task):
                    continue
                await self._run_task(task)
            finally:
                self._queue.task_done()

    async def _mark_running(self, task: DownloadTask) -> bool:
        """在锁内确认任务仍有效并切换为运行状态。"""
        async with self._lock:
            current = self._tasks.get(task.task_id)
            if current is not task or task.status != TaskStatus.QUEUED:
                return False
            task.status = TaskStatus.RUNNING
            task.started_at = _now_text()
            return True

    async def _run_task(self, task: DownloadTask) -> None:
        """执行任务处理器并记录成功、失败、拦截或取消状态。"""
        try:
            await self.processor(task)
            task.status = TaskStatus.COMPLETED
            task.detail = task.detail or "文件发送完成"
        except TaskCancelled as exc:
            task.status = TaskStatus.CANCELLED
            task.detail = str(exc) or "用户取消任务"
        except TaskBlocked as exc:
            task.status = TaskStatus.BLOCKED
            task.detail = str(exc)
        except Exception as exc:
            task.status = TaskStatus.FAILED
            task.detail = str(exc)
        finally:
            task.finished_at = _now_text()
            async with self._lock:
                self._tasks.pop(task.task_id, None)
            await self._notify_finished(task)

    async def _notify_finished(self, task: DownloadTask) -> None:
        """调用终态回调，避免持久化异常导致工作协程退出。"""
        try:
            await self.on_finished(task)
        except Exception:
            logger.exception("JM 任务终态回调失败：%s", task.task_id)


def new_task_id() -> str:
    """生成便于用户输入的八位任务 ID。"""
    return secrets.token_hex(4)


def raise_if_cancelled(task: DownloadTask) -> None:
    """在安全检查点将取消标记转换为任务取消异常。"""
    if task.cancel_requested:
        raise TaskCancelled("用户取消任务")


def _now_text() -> str:
    """返回带本地时区的秒级 ISO 时间。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")
