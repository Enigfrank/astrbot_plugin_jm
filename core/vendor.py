import importlib
import sys
from pathlib import Path


_VENDOR_MODULE_PREFIXES = (
    "jmcomic",
    "curl_cffi",
    "common",
    "cffi",
    "_cffi_backend",
    "certifi",
    "yaml",
    "Crypto",
    "PIL",
    "rich",
    "pygments",
    "markdown_it",
    "mdurl",
    "pycparser",
)


def ensure_vendor_path() -> None:
    """把插件自带 vendor 目录加入模块搜索路径。"""
    vendor_dir = get_vendor_dir()
    if vendor_dir.is_dir():
        vendor_path = str(vendor_dir)
        if vendor_path not in sys.path:
            sys.path.insert(0, vendor_path)


def get_vendor_dir() -> Path:
    """返回插件自带 vendor 目录。"""
    return Path(__file__).resolve().parents[1] / "vendor"


def load_jmcomic():
    """强制从插件 vendor 目录加载可用的 jmcomic 模块。"""
    vendor_dir = get_vendor_dir()
    if not vendor_dir.is_dir():
        raise ImportError(f"插件 vendor 目录不存在：{vendor_dir}")

    removed_modules = _pop_vendor_modules()
    original_path = list(sys.path)

    try:
        _prefer_vendor_path(vendor_dir)
        _invalidate_vendor_import_caches(vendor_dir)
        jmcomic = _load_vendor_jmcomic(vendor_dir)
        _validate_jmcomic(jmcomic)
        return jmcomic
    except Exception:
        _restore_modules(removed_modules)
        raise
    finally:
        _keep_vendor_path(vendor_dir, original_path)


def _pop_vendor_modules() -> dict[str, object]:
    """移除可能被全局依赖污染的 vendor 模块缓存。"""
    removed = {}
    for name in list(sys.modules):
        if _is_vendor_module_name(name):
            removed[name] = sys.modules.pop(name)
    return removed


def _restore_modules(modules: dict[str, object]) -> None:
    """导入失败时恢复之前的模块缓存。"""
    for name in list(sys.modules):
        if _is_vendor_module_name(name):
            sys.modules.pop(name)
    sys.modules.update(modules)


def _prefer_vendor_path(vendor_dir: Path) -> None:
    """导入 vendor 依赖时临时避开有权限问题的全局插件依赖目录。"""
    vendor_path = str(vendor_dir)
    sys.path[:] = [
        vendor_path,
        *[
            path
            for path in sys.path
            if path != vendor_path and not _is_astrbot_data_site_packages(path)
        ],
    ]


def _load_vendor_jmcomic(vendor_dir: Path):
    """直接从 vendor/jmcomic/__init__.py 加载 jmcomic 包。"""
    package_dir = vendor_dir / "jmcomic"
    init_file = package_dir / "__init__.py"
    if not init_file.is_file():
        raise ImportError(f"插件 vendor 中缺少 jmcomic 入口文件：{init_file}")

    spec = importlib.util.spec_from_file_location(
        "jmcomic",
        init_file,
        submodule_search_locations=[str(package_dir)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"无法创建 jmcomic vendor 加载器：{init_file}")

    module = importlib.util.module_from_spec(spec)
    sys.modules["jmcomic"] = module
    spec.loader.exec_module(module)
    return module


def _invalidate_vendor_import_caches(vendor_dir: Path) -> None:
    """刷新 vendor 相关 import 缓存，适配 AstrBot 长进程热加载。"""
    importlib.invalidate_caches()
    vendor_root = _normalize_path(vendor_dir)
    for cached_path in list(sys.path_importer_cache):
        normalized = _normalize_path(cached_path)
        if normalized.startswith(vendor_root) or _is_astrbot_data_site_packages(cached_path):
            sys.path_importer_cache.pop(cached_path, None)


def _keep_vendor_path(vendor_dir: Path, original_path: list[str]) -> None:
    """导入完成后恢复搜索路径，同时保持 vendor 优先。"""
    vendor_path = str(vendor_dir)
    sys.path[:] = [
        vendor_path,
        *[path for path in original_path if path != vendor_path],
    ]


def _validate_jmcomic(jmcomic) -> None:
    """确认加载到的 jmcomic 模块具备插件依赖的 API。"""
    missing = [
        name
        for name in ("create_option_by_file", "download_album")
        if not callable(getattr(jmcomic, name, None))
    ]
    if missing:
        module_file = getattr(jmcomic, "__file__", "unknown")
        raise ImportError(f"jmcomic 模块缺少 API {missing}，来源：{module_file}")


def _is_vendor_module_name(name: str) -> bool:
    """判断模块名是否属于插件 vendor 依赖链。"""
    return any(
        name == prefix or name.startswith(prefix + ".")
        for prefix in _VENDOR_MODULE_PREFIXES
    )


def _is_astrbot_data_site_packages(path: str) -> bool:
    """识别 AstrBot 数据目录里的全局插件依赖路径。"""
    normalized = _normalize_path(path)
    return normalized.endswith(r".astrbot\data\site-packages")


def _normalize_path(path: str | Path) -> str:
    """把路径规整成小写绝对路径，便于比较缓存项。"""
    try:
        return str(Path(path).resolve()).lower()
    except OSError:
        return str(path).lower()
