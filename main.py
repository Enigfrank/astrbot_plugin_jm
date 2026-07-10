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


PLUGIN_NAME = "astrbot_plugin_jm"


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

    @filter.command("jm")
    async def download_jm(self, event: AstrMessageEvent, album: str = ""):
        """处理 /jm <漫画编号> 指令。"""
        album_id = self._resolve_album_id(event, album)
        if not album_id:
            yield event.plain_result("用法：/jm 1450016")
            return

        logger.info(
            "[JM] 用户 %s 请求下载 JM%s",
            _format_requester(event),
            album_id,
        )
        if album_id in self.config.album_id_blacklist:
            logger.info("[JM] JM%s 命中漫画编号黑名单，已跳过下载", album_id)
            yield event.plain_result(f"JM{album_id} 在漫画编号黑名单中，已跳过下载。")
            return

        paths = create_job_paths(self.data_dir, album_id)
        password = generate_password()

        try:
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
            await event.send(
                event.chain_result(
                    [File(name=archive_path.name, file=str(archive_path.resolve()))]
                )
            )
            await event.send(event.plain_result(f"压缩包密码：{password}"))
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

    def _resolve_album_id(self, event: AstrMessageEvent, album: str) -> str | None:
        """从命令参数或原始消息中解析 JM 漫画编号。"""
        album_id = extract_album_id(album)
        if album_id:
            return album_id

        message = getattr(event, "message_str", "")
        _, _, raw_arg = str(message).partition(" ")
        return extract_album_id(raw_arg)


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
