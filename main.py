import asyncio
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.message.components import File

try:
    from astrbot.core.star.star_tools import StarTools
except ImportError:
    StarTools = None

from .core.album_id import extract_album_id
from .core.archive import ArchiveError, create_encrypted_zip
from .core.config import PluginConfig
from .core.downloader import (
    DownloadError,
    JmDownloadClient,
    MissingDependencyError,
    TagBlacklistedError,
)
from .core.history import HistoryEntry, HistoryStore
from .core.passwords import generate_password
from .core.pathing import cleanup_job, create_job_paths, directory_has_files
from .core.recall import (
    OneBotFileSendResult,
    revoke_onebot_message_after_delay,
    send_onebot_file,
)
from .core.tasks import (
    DownloadTask,
    DownloadTaskQueue,
    TaskBlocked,
    TaskCancelled,
    TaskStatus,
    new_task_id,
    raise_if_cancelled,
)


PLUGIN_NAME = "astrbot_plugin_jm"
FILE_RECALL_DELAY_SECONDS = 90


class JmComicPlugin(Star):
    """通过 /jm 指令下载 JM 漫画并发送加密压缩包。"""

    def __init__(self, context: Context, config: Any = None):
        """初始化插件配置、数据目录和下载客户端。"""
        super().__init__(context)
        self.config = PluginConfig.from_astr_config(config)
        logger.info(
            "[JM] 插件配置已加载，并发下载数=%s，漫画编号黑名单=%s，辅助 TAG 黑名单=%s",
            self.config.max_concurrent_downloads,
            list(self.config.album_id_blacklist),
            list(self.config.tag_blacklist),
        )
        self.data_dir = _get_plugin_data_dir()
        self.downloader = JmDownloadClient(self.config)
        self.history = HistoryStore(self.data_dir / "history.json", per_user_limit=20)
        self.task_queue = DownloadTaskQueue(
            self.config.max_concurrent_downloads,
            self._process_download_task,
            self._record_task_history,
        )
        self._revoke_tasks: set[asyncio.Task] = set()

    @filter.command("jm")
    async def download_jm(
        self,
        event: AstrMessageEvent,
        album: str = "",
        extra: str = "",
    ):
        """处理 /jm 子命令及漫画下载请求。"""
        command_arg = self._resolve_command_arg(event, album, extra)
        command_parts = command_arg.split()
        command = command_parts[0].casefold() if command_parts else ""
        if command == "help":
            yield event.plain_result(_help_text())
            return
        if command == "week":
            async for result in self._send_week_ranking(event):
                yield result
            return
        if command == "status":
            yield event.plain_result(
                await self._get_status_text(_get_event_identity(event, "get_sender_id"))
            )
            return
        if command == "cancel":
            requested_task_id = command_parts[1] if len(command_parts) > 1 else ""
            yield event.plain_result(
                await self._cancel_task(
                    _get_event_identity(event, "get_sender_id"),
                    requested_task_id,
                )
            )
            return
        if command == "history":
            yield event.plain_result(
                await self._get_history_text(_get_event_identity(event, "get_sender_id"))
            )
            return

        album_id = extract_album_id(command_arg)
        if not album_id:
            yield event.plain_result("参数无效。发送 /jm help 查看帮助。")
            return

        requester = _format_requester(event)
        user_id = _get_event_identity(event, "get_sender_id") or "unknown"
        logger.info(
            "[JM] 用户 %s 请求下载 JM%s",
            requester,
            album_id,
        )
        if album_id in self.config.album_id_blacklist:
            logger.info("[JM] JM%s 命中ID黑名单，已跳过下载", album_id)
            await self._record_immediate_history(
                user_id,
                album_id,
                TaskStatus.BLOCKED,
                "命中漫画ID黑名单",
            )
            yield event.plain_result(f"JM{album_id} 在漫画ID黑名单中，已跳过下载。")
            return

        try:
            task = await self.task_queue.submit(
                user_id=user_id,
                requester=requester,
                album_id=album_id,
                event=event,
            )
        except RuntimeError as exc:
            yield event.plain_result(f"无法创建下载任务：{exc}")
            return

        position = await self._get_task_queue_position(user_id, task.task_id)
        if position is None:
            state_text = "已开始处理"
        else:
            state_text = f"当前排队第 {position} 位"
        yield event.plain_result(
            f"JM{album_id} 已加入下载队列。\n"
            f"任务ID：{task.task_id}\n"
            f"状态：{state_text}"
        )

    async def terminate(self) -> None:
        """插件停止时关闭队列，但不强制终止运行中的下载线程。"""
        await self.task_queue.shutdown()
        logger.info("[JM] 下载队列已停止接收新任务")

    async def _process_download_task(self, task: DownloadTask) -> None:
        """执行单个队列任务，并在安全检查点响应取消请求。"""
        event = task.event
        album_id = task.album_id
        paths = create_job_paths(self.data_dir, album_id)
        password = generate_password()

        try:
            raise_if_cancelled(task)
            try:
                album_info = await asyncio.to_thread(
                    self.downloader.get_album_info,
                    album_id,
                    paths.download_dir,
                )
                raise_if_cancelled(task)
                await event.send(event.plain_result(album_info))
            except MissingDependencyError as exc:
                await event.send(event.plain_result(str(exc)))
                raise
            except DownloadError as exc:
                logger.warning("[JM] %s", exc)
                await event.send(
                    event.plain_result(
                        f"JM{album_id} 信息查询失败，继续尝试下载：{exc}"
                    )
                )

            raise_if_cancelled(task)
            await event.send(
                event.plain_result(
                    f"任务 {task.task_id} 开始处理 JM{album_id}，"
                    "下载和压缩可能需要一些时间。"
                )
            )

            await asyncio.to_thread(
                self.downloader.download_album,
                album_id,
                paths.download_dir,
            )
            raise_if_cancelled(task)
            if not directory_has_files(paths.download_dir):
                raise DownloadError(
                    "下载完成但未找到图片文件，请检查漫画编号或访问限制。"
                )

            archive_path = await asyncio.to_thread(
                create_encrypted_zip,
                paths.download_dir,
                paths.archive_path,
                password,
            )
            raise_if_cancelled(task)
            file_result = await self._send_archive_file(event, archive_path)
            await event.send(event.plain_result(f"压缩包密码：{password}"))
            self._schedule_file_recall(event, file_result, album_id)
        except TaskCancelled:
            await event.send(event.plain_result(f"任务 {task.task_id} 已取消。"))
            raise
        except TagBlacklistedError as exc:
            await event.send(event.plain_result(str(exc)))
            raise TaskBlocked(str(exc)) from exc
        except MissingDependencyError:
            raise
        except (DownloadError, ArchiveError) as exc:
            logger.warning(str(exc))
            await event.send(event.plain_result(str(exc)))
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            message = f"JM{album_id} 处理失败：{exc}"
            await event.send(event.plain_result(message))
            raise RuntimeError(message) from exc
        finally:
            if self.config.cleanup_after_send or task.cancel_requested:
                await asyncio.to_thread(cleanup_job, paths)

    async def _record_task_history(self, task: DownloadTask) -> None:
        """把任务终态持久化到用户历史记录。"""
        entry = HistoryEntry(
            task_id=task.task_id,
            user_id=task.user_id,
            album_id=task.album_id,
            status=task.status.value,
            created_at=task.created_at,
            finished_at=task.finished_at,
            detail=task.detail,
        )
        await asyncio.to_thread(self.history.add, entry)
        logger.info(
            "[JM] 任务 %s 结束：用户=%s，JM%s，状态=%s",
            task.task_id,
            task.requester,
            task.album_id,
            task.status.value,
        )

    async def _record_immediate_history(
        self,
        user_id: str,
        album_id: str,
        status: TaskStatus,
        detail: str,
    ) -> None:
        """记录未进入下载队列便结束的请求。"""
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        entry = HistoryEntry(
            task_id=new_task_id(),
            user_id=user_id,
            album_id=album_id,
            status=status.value,
            created_at=now,
            finished_at=now,
            detail=detail,
        )
        await asyncio.to_thread(self.history.add, entry)

    async def _get_status_text(self, user_id: str) -> str:
        """格式化指定用户的活动任务状态。"""
        tasks = await self.task_queue.get_user_tasks(user_id or "unknown")
        if not tasks:
            return "当前没有活动中的 JM 下载任务。"

        lines = ["当前 JM 下载任务"]
        for task in tasks:
            suffix = ""
            if task.queue_position is not None:
                suffix = f"，队列第 {task.queue_position} 位"
            lines.append(
                f"{task.task_id} | JM{task.album_id} | "
                f"{_task_status_text(task.status)}{suffix}"
            )
        return "\n".join(lines)

    async def _cancel_task(self, user_id: str, task_id: str) -> str:
        """取消用户自己的指定任务或最新活动任务。"""
        result = await self.task_queue.cancel(user_id or "unknown", task_id)
        if result is None:
            return "未找到可取消的任务，请使用 /jm status 查看活动任务。"
        if result.status == TaskStatus.CANCELLED:
            return f"任务 {result.task_id}（JM{result.album_id}）已取消。"
        return (
            f"任务 {result.task_id}（JM{result.album_id}）已请求取消。\n"
            "当前下载调用结束后将停止处理，不会压缩或发送文件。"
        )

    async def _get_history_text(self, user_id: str) -> str:
        """格式化用户最近二十条持久化下载历史。"""
        entries = await asyncio.to_thread(
            self.history.list_for_user,
            user_id or "unknown",
        )
        if not entries:
            return "暂无 JM 下载历史。"

        lines = ["最近 JM 下载历史"]
        for entry in entries:
            detail = _shorten_text(entry.detail, 60)
            suffix = f" | {detail}" if detail else ""
            lines.append(
                f"{_format_history_time(entry.finished_at)} | {entry.task_id} | "
                f"JM{entry.album_id} | {_history_status_text(entry.status)}{suffix}"
            )
        return "\n".join(lines)

    async def _get_task_queue_position(
        self,
        user_id: str,
        task_id: str,
    ) -> int | None:
        """查询刚提交任务的实时队列位置。"""
        tasks = await self.task_queue.get_user_tasks(user_id)
        for task in tasks:
            if task.task_id == task_id:
                return task.queue_position
        return None

    async def _send_week_ranking(self, event: AstrMessageEvent):
        """查询周排行榜并向当前会话返回处理结果。"""
        logger.info("[JM] 用户 %s 请求查看 JM 周排行榜", _format_requester(event))
        try:
            ranking = await asyncio.to_thread(self.downloader.get_week_ranking)
        except (DownloadError, MissingDependencyError) as exc:
            logger.warning("[JM] %s", exc)
            yield event.plain_result(str(exc))
            return
        except Exception as exc:
            logger.error(traceback.format_exc())
            yield event.plain_result(f"JM 周排行榜获取失败：{exc}")
            return
        yield event.plain_result(ranking)

    async def _send_archive_file(
        self,
        event: AstrMessageEvent,
        archive_path: Path,
    ) -> OneBotFileSendResult | None:
        """发送压缩包，并在 QQ OneBot 环境中保留撤回所需消息 ID。"""
        result = await send_onebot_file(event, archive_path)
        if result is not None:
            return result

        await event.send(
            event.chain_result(
                [File(name=archive_path.name, file=str(archive_path.resolve()))]
            )
        )
        return None

    def _schedule_file_recall(
        self,
        event: AstrMessageEvent,
        result: OneBotFileSendResult | None,
        album_id: str,
    ) -> None:
        """在密码发送后为可撤回的 QQ 文件消息启动 90 秒倒计时。"""
        if result is None:
            logger.info("[JM] JM%s 当前平台不支持文件定时撤回", album_id)
            return
        if result.message_id is None:
            logger.warning("[JM] JM%s 文件已发送但未返回 message_id，无法定时撤回", album_id)
            return

        task = asyncio.create_task(
            self._revoke_file_after_delay(event, result.message_id, album_id),
            name=f"jm-recall-{album_id}",
        )
        self._revoke_tasks.add(task)
        task.add_done_callback(self._revoke_tasks.discard)
        logger.info(
            "[JM] JM%s 文件将在 %s 秒后撤回，message_id=%s",
            album_id,
            FILE_RECALL_DELAY_SECONDS,
            result.message_id,
        )

    async def _revoke_file_after_delay(
        self,
        event: AstrMessageEvent,
        message_id: str | int,
        album_id: str,
    ) -> None:
        """等待倒计时结束后撤回 QQ OneBot 文件消息并记录结果。"""
        try:
            await revoke_onebot_message_after_delay(
                event,
                message_id,
                FILE_RECALL_DELAY_SECONDS,
            )
            logger.info("[JM] JM%s 文件已定时撤回，message_id=%s", album_id, message_id)
        except asyncio.CancelledError:
            logger.info("[JM] JM%s 文件定时撤回任务已取消", album_id)
            raise
        except Exception as exc:
            logger.warning(
                "[JM] JM%s 文件定时撤回失败，message_id=%s：%s",
                album_id,
                message_id,
                exc,
            )

    def _resolve_command_arg(
        self,
        event: AstrMessageEvent,
        album: str,
        extra: str = "",
    ) -> str:
        """从命令参数或原始消息获取 /jm 后的完整文本。"""
        message = str(getattr(event, "message_str", ""))
        _, _, raw_arg = message.partition(" ")
        if raw_arg.strip():
            return raw_arg.strip()
        return " ".join(
            value for value in (str(album or "").strip(), str(extra or "").strip()) if value
        )


def _get_plugin_data_dir() -> Path:
    """获取插件数据目录并确保它存在。"""
    if StarTools is not None:
        data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
    else:
        data_dir = Path(__file__).resolve().parents[2] / "plugin_data" / PLUGIN_NAME
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _format_requester(event: AstrMessageEvent) -> str:
    """提取请求者名称和 ID，供下载审计日志使用。"""
    name = _get_event_identity(event, "get_sender_name")
    user_id = _get_event_identity(event, "get_sender_id")
    if name and user_id:
        return f"{name}/{user_id}"
    return name or user_id or "unknown"


def _get_event_identity(event: AstrMessageEvent, method_name: str) -> str:
    """安全调用事件身份方法并规范化返回文本。"""
    method = getattr(event, method_name, None)
    if not callable(method):
        return ""
    try:
        return str(method() or "").strip()
    except Exception:
        return ""


def _help_text() -> str:
    """返回 JM 插件的聊天帮助菜单。"""
    return "\n".join(
        [
            "JM 漫画下载插件帮助",
            "/jm <漫画编号>  查询信息后下载并发送密码 ZIP",
            "/jm <漫画链接>  从链接中识别漫画编号后下载",
            "/jm week  获取当前周排行榜前 20 名",
            "/jm status  查看自己的活动任务和队列位置",
            "/jm cancel [任务ID]  取消指定任务或最新活动任务",
            "/jm history  查看自己的最近 20 条下载历史",
            "/jm help  显示本帮助菜单",
            "下载受编号黑名单和辅助 TAG 黑名单限制。",
        ]
    )


def _task_status_text(status: TaskStatus) -> str:
    """将活动任务状态转换为用户可读文本。"""
    labels = {
        TaskStatus.QUEUED: "排队中",
        TaskStatus.RUNNING: "下载中",
        TaskStatus.CANCELLING: "取消中",
    }
    return labels.get(status, status.value)


def _history_status_text(status: str) -> str:
    """将历史记录状态转换为用户可读文本。"""
    labels = {
        TaskStatus.COMPLETED.value: "成功",
        TaskStatus.FAILED.value: "失败",
        TaskStatus.BLOCKED.value: "已拦截",
        TaskStatus.CANCELLED.value: "已取消",
    }
    return labels.get(status, status)


def _format_history_time(value: str) -> str:
    """将 ISO 时间格式化为紧凑的本地显示时间。"""
    try:
        return datetime.fromisoformat(value).strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        return value or "未知时间"


def _shorten_text(value: str, limit: int) -> str:
    """清理单行文本并限制历史详情长度。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
