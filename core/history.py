"""下载历史的 JSON 持久化存储。"""

import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class HistoryEntry:
    """记录一次下载任务的最终结果。"""

    task_id: str
    user_id: str
    album_id: str
    status: str
    created_at: str
    finished_at: str
    detail: str = ""


class HistoryStore:
    """按用户限制条数并原子写入 JSON 历史文件。"""

    def __init__(self, file_path: Path, per_user_limit: int = 20) -> None:
        """初始化历史文件路径并加载已有记录。"""
        self.file_path = Path(file_path)
        self.per_user_limit = max(1, int(per_user_limit))
        self._lock = threading.Lock()
        self._entries = self._load_entries()

    def add(self, entry: HistoryEntry) -> None:
        """追加历史记录并裁剪该用户的旧记录。"""
        with self._lock:
            self._entries.append(entry)
            user_entries = [
                item for item in self._entries if item.user_id == entry.user_id
            ]
            overflow = len(user_entries) - self.per_user_limit
            if overflow > 0:
                remove_ids = {item.task_id for item in user_entries[:overflow]}
                self._entries = [
                    item
                    for item in self._entries
                    if not (
                        item.user_id == entry.user_id and item.task_id in remove_ids
                    )
                ]
            self._write_entries()

    def list_for_user(self, user_id: str) -> list[HistoryEntry]:
        """按时间倒序返回指定用户的历史记录。"""
        with self._lock:
            entries = [item for item in self._entries if item.user_id == user_id]
            return list(reversed(entries[-self.per_user_limit :]))

    def _load_entries(self) -> list[HistoryEntry]:
        """读取历史文件，损坏或不存在时返回空列表。"""
        if not self.file_path.is_file():
            return []
        try:
            payload = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return []
        if not isinstance(payload, dict):
            return []
        raw_entries = payload.get("entries", [])
        if not isinstance(raw_entries, list):
            return []

        entries = []
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            try:
                entries.append(HistoryEntry(**item))
            except TypeError:
                continue
        return entries

    def _write_entries(self) -> None:
        """通过临时文件替换方式原子保存历史记录。"""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.file_path.with_suffix(self.file_path.suffix + ".tmp")
        payload = {
            "version": 1,
            "entries": [asdict(entry) for entry in self._entries],
        }
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temp_path.replace(self.file_path)
