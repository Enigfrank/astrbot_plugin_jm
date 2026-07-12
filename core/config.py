from dataclasses import dataclass
from typing import Any


def _get_config_value(config: Any, key: str, default: Any) -> Any:
    """兼容 dict 与 AstrBotConfig 的配置读取方式。"""
    if config is None:
        return default
    if isinstance(config, dict):
        return config.get(key, default)
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            value = getter(key)
            return default if value is None else value
    return getattr(config, key, default)


def _normalize_domain_list(value: Any) -> tuple[str, ...]:
    """把配置中的域名列表规范化为元组。"""
    if isinstance(value, str):
        domains = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        domains = [str(part).strip() for part in value]
    else:
        domains = []

    cleaned = tuple(domain for domain in domains if domain)
    return cleaned or ("18comic.vip", "18comic.org")


def _normalize_positive_int(value: Any, default: int) -> int:
    """把配置值规范化为正整数。"""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _normalize_album_id_list(value: Any) -> tuple[str, ...]:
    """把漫画编号黑名单规范化为去重的数字字符串元组。"""
    if isinstance(value, str):
        album_ids = value.replace("\n", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        album_ids = value
    else:
        album_ids = []

    normalized = []
    for album_id in album_ids:
        cleaned = str(album_id).strip()
        if cleaned.isdigit() and cleaned not in normalized:
            normalized.append(cleaned)
    return tuple(normalized)


def _normalize_tag_list(value: Any) -> tuple[str, ...]:
    """把辅助 TAG 黑名单规范化为去重的小写元组。"""
    if isinstance(value, str):
        tags = value.replace("\n", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        tags = value
    else:
        tags = []

    normalized = []
    for tag in tags:
        cleaned = str(tag).strip().casefold()
        if cleaned and cleaned not in normalized:
            normalized.append(cleaned)
    return tuple(normalized)


@dataclass(frozen=True)
class PluginConfig:
    """JM 插件运行配置。"""

    client_impl: str = "api"
    domains: tuple[str, ...] = ("18comic.vip", "18comic.org")
    proxy: str = ""
    avs_cookie: str = ""
    retry_times: int = 5
    image_threads: int = 8
    photo_threads: int = 4
    cleanup_after_send: bool = True
    max_concurrent_downloads: int = 1
    album_id_blacklist: tuple[str, ...] = ()
    tag_blacklist: tuple[str, ...] = ()

    @classmethod
    def from_astr_config(cls, config: Any) -> "PluginConfig":
        """从 AstrBot 配置对象构造插件配置。"""
        client_impl = str(_get_config_value(config, "client_impl", "api") or "api")
        if client_impl not in {"api", "html"}:
            client_impl = "api"

        return cls(
            client_impl=client_impl,
            domains=_normalize_domain_list(
                _get_config_value(config, "domain_html", ["18comic.vip", "18comic.org"])
            ),
            proxy=str(_get_config_value(config, "proxy", "") or "").strip(),
            avs_cookie=str(_get_config_value(config, "avs_cookie", "") or "").strip(),
            retry_times=_normalize_positive_int(
                _get_config_value(config, "retry_times", 5),
                5,
            ),
            image_threads=_normalize_positive_int(
                _get_config_value(config, "image_threads", 8),
                8,
            ),
            photo_threads=_normalize_positive_int(
                _get_config_value(config, "photo_threads", 4),
                4,
            ),
            cleanup_after_send=bool(
                _get_config_value(config, "cleanup_after_send", True)
            ),
            max_concurrent_downloads=_normalize_positive_int(
                _get_config_value(config, "max_concurrent_downloads", 1),
                1,
            ),
            album_id_blacklist=_normalize_album_id_list(
                _get_config_value(config, "album_id_blacklist", [])
            ),
            tag_blacklist=_normalize_tag_list(
                _get_config_value(config, "tag_blacklist", [])
            ),
        )
