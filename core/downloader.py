from pathlib import Path

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

from .config import PluginConfig
from .vendor import load_jmcomic


class DownloadError(RuntimeError):
    """表示 JM 下载流程失败。"""


class MissingDependencyError(RuntimeError):
    """表示运行插件所需依赖未安装。"""


class TagBlacklistedError(DownloadError):
    """表示漫画命中移动端 API TAG 黑名单。"""

    def __init__(self, album_id: str, matched_tags: tuple[str, ...]):
        """记录被辅助黑名单命中的漫画和 TAG。"""
        self.album_id = album_id
        self.matched_tags = matched_tags
        super().__init__(
            f"JM{album_id} 命中移动端 API TAG 黑名单，已跳过下载："
            f"{', '.join(matched_tags)}"
        )


class JmDownloadClient:
    """封装 jmcomic 下载调用。"""

    def __init__(self, config: PluginConfig):
        """保存下载配置。"""
        self.config = config

    def download_album(self, album_id: str, download_dir: Path) -> Path:
        """下载指定 JM 漫画到目标目录。"""
        try:
            jmcomic = load_jmcomic()
        except ImportError as exc:
            raise MissingDependencyError(
                "jmcomic 依赖加载失败，无法下载漫画。"
                f"原因：{exc}。"
                "请确认插件 vendor 目录完整，或重新安装 requirements.txt。"
            ) from exc

        download_dir = Path(download_dir)
        download_dir.mkdir(parents=True, exist_ok=True)
        option_file = download_dir.parent / "jm_option.yml"
        option_file.write_text(
            self._build_option_text(download_dir),
            encoding="utf-8",
        )

        try:
            option = jmcomic.create_option_by_file(str(option_file))
            if self.config.tag_blacklist:
                matched_tags = _check_api_tag_blacklist(
                    option,
                    album_id,
                    self.config.tag_blacklist,
                )
                if matched_tags:
                    raise TagBlacklistedError(album_id, matched_tags)
            try:
                jmcomic.download_album(album_id, option, check_exception=True)
            except TypeError:
                jmcomic.download_album(album_id, option)
        except TagBlacklistedError:
            raise
        except MissingDependencyError:
            raise
        except Exception as exc:
            raise DownloadError(f"JM{album_id} 下载失败：{exc}") from exc

        return download_dir

    def _build_option_text(self, download_dir: Path) -> str:
        """生成 jmcomic option.yml 内容。"""
        domain_lines = "\n".join(f"      - {domain}" for domain in self.config.domains)
        proxies = _quote_yaml(self.config.proxy) if self.config.proxy else "system"
        base_dir = _quote_yaml(_as_yaml_path(download_dir))
        lines = [
            "log: true",
            "client:",
            f"  impl: {self.config.client_impl}",
            "  domain:",
            "    html:",
            domain_lines,
            f"  retry_times: {self.config.retry_times}",
            "  cache: null",
            "  postman:",
            "    meta_data:",
            f"      proxies: {proxies}",
        ]

        if self.config.avs_cookie:
            lines.extend(
                [
                    "      cookies:",
                    f"        AVS: {_quote_yaml(self.config.avs_cookie)}",
                ]
            )

        lines.extend(
            [
                "download:",
                "  cache: false",
                "  image:",
                "    decode: true",
                "    suffix: .jpg",
                "  threading:",
                f"    image: {self.config.image_threads}",
                f"    photo: {self.config.photo_threads}",
                "dir_rule:",
                f"  base_dir: {base_dir}",
                "  rule: 'Bd / Aid / Pindex'",
                "",
            ]
        )
        return "\n".join(lines)


def _as_yaml_path(path: Path) -> str:
    """把 Windows 路径转换为 YAML 友好的正斜杠路径。"""
    return str(path.resolve()).replace("\\", "/")


def _quote_yaml(value: str) -> str:
    """把字符串包装为简单 YAML 单引号标量。"""
    return "'" + value.replace("'", "''") + "'"


def _check_api_tag_blacklist(
    option,
    album_id: str,
    blacklist: tuple[str, ...],
) -> tuple[str, ...]:
    """通过移动端 API 检查辅助 TAG 黑名单，失败时放行下载。"""
    try:
        album = option.new_jm_client(impl="api").get_album_detail(album_id)
    except Exception as exc:
        logger.warning(
            "[JM] JM%s 移动端 API TAG 检查失败，辅助黑名单不拦截：%s",
            album_id,
            exc,
        )
        return ()

    album_tags = _normalize_album_tags(getattr(album, "tags", ()))
    matched_tags = _find_blacklisted_tags(album_tags, blacklist)
    logger.info(
        "[JM] JM%s 移动端 API TAG 检查：漫画 TAG=%s，黑名单=%s，命中=%s",
        album_id,
        list(album_tags),
        list(blacklist),
        list(matched_tags),
    )
    return matched_tags


def _normalize_album_tags(tags: object) -> tuple[str, ...]:
    """将移动端 API 返回的 TAG 转换为文本元组。"""
    if isinstance(tags, str):
        tag_values = (tags,)
    elif isinstance(tags, (list, tuple, set)):
        tag_values = tags
    else:
        return ()

    return tuple(str(tag).strip() for tag in tag_values if str(tag).strip())


def _find_blacklisted_tags(
    tags: tuple[str, ...],
    blacklist: tuple[str, ...],
) -> tuple[str, ...]:
    """返回与辅助黑名单关键字包含匹配的 API TAG。"""
    matched_tags = []
    for tag in tags:
        normalized_tag = tag.casefold()
        if any(keyword in normalized_tag for keyword in blacklist):
            matched_tags.append(tag)
    return tuple(matched_tags)
