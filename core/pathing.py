import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .passwords import generate_password


@dataclass(frozen=True)
class JobPaths:
    """记录一次下载任务使用的路径。"""

    root_dir: Path
    download_dir: Path
    archive_path: Path


def create_job_paths(data_dir: Path, album_id: str) -> JobPaths:
    """为一次 JM 下载创建隔离任务目录。"""
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = generate_password(6)
    root_dir = Path(data_dir) / "jobs" / f"JM{album_id}-{stamp}-{suffix}"
    download_dir = root_dir / "download"
    archive_path = root_dir / f"JM{album_id}.zip"
    download_dir.mkdir(parents=True, exist_ok=True)
    return JobPaths(
        root_dir=root_dir,
        download_dir=download_dir,
        archive_path=archive_path,
    )


def directory_has_files(root_dir: Path) -> bool:
    """检查目录下是否存在至少一个文件。"""
    root_dir = Path(root_dir)
    return root_dir.is_dir() and any(path.is_file() for path in root_dir.rglob("*"))


def cleanup_job(paths: JobPaths) -> None:
    """删除一次任务产生的临时文件。"""
    if paths.root_dir.exists():
        shutil.rmtree(paths.root_dir, ignore_errors=True)
