import asyncio
import traceback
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
from .core.passwords import generate_password
from .core.pathing import cleanup_job, create_job_paths, directory_has_files
from .core.recall import (
    OneBotFileSendResult,
    revoke_onebot_message_after_delay,
    send_onebot_file,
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
            "[JM] 插件配置已加载，漫画编号黑名单=%s，辅助 TAG 黑名单=%s",
            list(self.config.album_id_blacklist),
            list(self.config.tag_blacklist),
        )
        self.data_dir = _get_plugin_data_dir()
        self.downloader = JmDownloadClient(self.config)
        self._revoke_tasks: set[asyncio.Task] = set()

    @filter.command("jm")
    async def download_jm(self, event: AstrMessageEvent, album: str = ""):
        """处理 /jm 子命令及漫画下载请求。"""
        command_arg = self._resolve_command_arg(event, album)
        command = command_arg.casefold()
        if command == "help":
            yield event.plain_result(_help_text())
            return
        if command == "week":
            async for result in self._send_week_ranking(event):
                yield result
            return

        album_id = extract_album_id(command_arg)
        if not album_id:
            yield event.plain_result("参数无效。发送 /jm help 查看帮助。")
            return

        logger.info(
            "[JM] 用户 %s 请求下载 JM%s",
            _format_requester(event),
            album_id,
        )
        if album_id in self.config.album_id_blacklist:
            logger.info("[JM] JM%s 命中ID黑名单，已跳过下载", album_id)
            yield event.plain_result(f"JM{album_id} 在漫画ID黑名单中，已跳过下载。")
            return

        paths = create_job_paths(self.data_dir, album_id)
        password = generate_password()

        try:
            try:
                album_info = await asyncio.to_thread(
                    self.downloader.get_album_info,
                    album_id,
                    paths.download_dir,
                )
                await event.send(event.plain_result(album_info))
            except MissingDependencyError as exc:
                yield event.plain_result(str(exc))
                return
            except (DownloadError, MissingDependencyError) as exc:
                logger.warning("[JM] %s", exc)
                await event.send(
                    event.plain_result(
                        f"JM{album_id} 信息查询失败，继续尝试下载：{exc}"
                    )
                )

            await event.send(
                event.plain_result(
                    f"开始处理 JM{album_id},下载和压缩可能需要一些时间。"
                )
            )

            await asyncio.to_thread(
                self.downloader.download_album,
                album_id,
                paths.download_dir,
            )
            if not directory_has_files(paths.download_dir):
                yield event.plain_result("下载完成但未找到图片文件，请检查漫画编号或访问限制。")
                return

            archive_path = await asyncio.to_thread(
                create_encrypted_zip,
                paths.download_dir,
                paths.archive_path,
                password,
            )
            file_result = await self._send_archive_file(event, archive_path)
            await event.send(event.plain_result(f"压缩包密码：{password}"))
            self._schedule_file_recall(event, file_result, album_id)
        except TagBlacklistedError as exc:
            yield event.plain_result(str(exc))
        except MissingDependencyError as exc:
            yield event.plain_result(str(exc))
        except (DownloadError, ArchiveError) as exc:
            logger.warning(str(exc))
            yield event.plain_result(str(exc))
        except Exception as exc:
            logger.error(traceback.format_exc())
            yield event.plain_result(f"JM{album_id} 处理失败：{exc}")
        finally:
            if self.config.cleanup_after_send:
                await asyncio.to_thread(cleanup_job, paths)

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

    def _resolve_command_arg(self, event: AstrMessageEvent, album: str) -> str:
        """从命令参数或原始消息获取 /jm 后的完整文本。"""
        command_arg = str(album or "").strip()
        if command_arg:
            return command_arg

        message = str(getattr(event, "message_str", ""))
        _, _, raw_arg = message.partition(" ")
        return raw_arg.strip()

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
            "/jm help  显示本帮助菜单",
            "下载受编号黑名单和辅助 TAG 黑名单限制。",
        ]
    )
