from pathlib import Path
from tempfile import TemporaryDirectory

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
            f"JM{album_id} 命中 TAG 黑名单，已跳过下载："
            f"{', '.join(matched_tags)}"
        )


class JmDownloadClient:
    """封装 jmcomic 下载调用。"""

    def __init__(self, config: PluginConfig):
        """保存下载配置。"""
        self.config = config

    def download_album(self, album_id: str, download_dir: Path) -> Path:
        """下载指定 JM 漫画到目标目录。"""
        download_dir = Path(download_dir)
        download_dir.mkdir(parents=True, exist_ok=True)

        try:
            jmcomic = self._load_jmcomic()
            option = self._create_option(jmcomic, download_dir)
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

    def get_album_info(self, album_id: str, work_dir: Path) -> str:
        """查询并按 jmv 的字段格式返回漫画详情文本。"""
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

        try:
            jmcomic = self._load_jmcomic()
            option = self._create_option(jmcomic, work_dir)
            album = option.new_jm_client().get_album_detail(album_id)
            return _format_album_info(jmcomic, album)
        except MissingDependencyError:
            raise
        except Exception as exc:
            raise DownloadError(f"JM{album_id} 信息查询失败：{exc}") from exc

    def get_week_ranking(self) -> str:
        """通过移动端 API 获取并格式化当前周排行榜。"""
        try:
            jmcomic = self._load_jmcomic()
            with TemporaryDirectory(prefix="astrbot_jm_week_") as temp_dir:
                option = self._create_option(jmcomic, Path(temp_dir) / "work")
                page = option.new_jm_client(impl="api").week_ranking(page=1)
            return _format_week_ranking(page)
        except MissingDependencyError:
            raise
        except Exception as exc:
            raise DownloadError(f"JM 周排行榜获取失败：{exc}") from exc

    def _load_jmcomic(self):
        """加载插件自带的 jmcomic 依赖并转换异常提示。"""
        try:
            return load_jmcomic()
        except ImportError as exc:
            raise MissingDependencyError(
                "jmcomic 依赖加载失败，无法继续处理。"
                f"原因：{exc}。"
                "请确认插件 vendor 目录完整，或重新安装 requirements.txt。"
            ) from exc

    def _create_option(self, jmcomic, work_dir: Path):
        """创建复用插件配置的 jmcomic Option 对象。"""
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        option_file = Path(work_dir).parent / "jm_option.yml"
        option_file.write_text(
            self._build_option_text(Path(work_dir)),
            encoding="utf-8",
        )
        return jmcomic.create_option_by_file(str(option_file))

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


def _format_album_info(jmcomic, album: object) -> str:
    """把漫画详情格式化为与 jmv 一致的可发送文本。"""
    album_id = _display_value(getattr(album, "album_id", ""), "未知")
    title = _display_value(getattr(album, "name", ""), "未知")
    text_tool = getattr(jmcomic, "JmcomicText", None)
    url = _call_text_tool(text_tool, "format_album_url", album_id)
    cover = _call_text_tool(text_tool, "get_album_cover_url", album_id)
    lines = [
        "JM 漫画信息",
        f"标题: {title}",
        f"ID: JM{album_id}",
    ]
    if url:
        lines.append(f"链接: {url}")
    if cover:
        lines.append(f"封面: {cover}")
    lines.extend(
        [
            f"作者: {_format_values(getattr(album, 'authors', ()), '未知')}",
            f"发布日期: {_display_value(getattr(album, 'pub_date', ''), '未知')}",
            f"更新日期: {_display_value(getattr(album, 'update_date', ''), '未知')}",
            f"总页数: {_display_value(getattr(album, 'page_count', ''), '未知')}",
            f"观看: {_display_value(getattr(album, 'views', ''), '未知')}",
            f"点赞: {_display_value(getattr(album, 'likes', ''), '未知')}",
            f"评论: {_display_value(getattr(album, 'comment_count', ''), '未知')}",
        ]
    )
    _append_info_line(lines, "标签", getattr(album, "tags", ()))
    _append_info_line(lines, "人物", getattr(album, "actors", ()))
    _append_info_line(lines, "作品", getattr(album, "works", ()))
    description = _display_value(getattr(album, "description", ""), "")
    if description:
        lines.append(f"简介: {description}")
    return "\n".join(lines)


def _format_week_ranking(page: object) -> str:
    """将 jmcomic 周榜页格式化为编号和标题列表。"""
    entries = list(_iter_rank_entries(page))[:20]
    if not entries:
        return "JM 周排行榜\n当前未获取到排行数据。"

    lines = ["JM 周排行榜（前 20）"]
    for index, (album_id, title) in enumerate(entries, start=1):
        lines.append(f"{index}. JM{album_id} {title}")
    return "\n".join(lines)


def _iter_rank_entries(page: object):
    """兼容 jmcomic 排行页的迭代器与原始 content 结构。"""
    iterator = getattr(page, "iter_id_title", None)
    if callable(iterator):
        yield from iterator()
        return

    for item in getattr(page, "content", ()):
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        album_id, details = item[0], item[1]
        title = details.get("name", "未知") if isinstance(details, dict) else details
        yield album_id, title


def _append_info_line(lines: list[str], label: str, values: object) -> None:
    """在详情文本中追加非空的多值字段。"""
    text = _format_values(values, "")
    if text:
        lines.append(f"{label}: {text}")


def _format_values(values: object, default: str) -> str:
    """将 TAG、作者等字段格式化为最多十项的单行文本。"""
    if isinstance(values, str):
        items = [values]
    elif isinstance(values, (list, tuple, set)):
        items = list(values)
    else:
        items = []

    cleaned = [_display_value(value, "") for value in items]
    cleaned = [value for value in cleaned if value]
    if not cleaned:
        return default
    if len(cleaned) > 10:
        return f"{', '.join(cleaned[:10])} ...等{len(cleaned)}个"
    return ", ".join(cleaned)


def _display_value(value: object, default: str) -> str:
    """将接口字段转换为适合聊天消息展示的单行文本。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text or default


def _call_text_tool(text_tool: object, method_name: str, album_id: str) -> str:
    """安全调用 jmcomic 的链接或封面格式化工具。"""
    method = getattr(text_tool, method_name, None)
    if not callable(method):
        return ""
    try:
        return _display_value(method(album_id), "")
    except Exception:
        return ""
