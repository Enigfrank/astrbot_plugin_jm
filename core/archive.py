import binascii
import secrets
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path


class ArchiveError(RuntimeError):
    """表示压缩包创建失败。"""


@dataclass(frozen=True)
class _ZipEntry:
    """记录 ZIP 中央目录需要的文件元数据。"""

    arcname: str
    crc32: int
    compressed_size: int
    uncompressed_size: int
    dos_time: int
    dos_date: int
    local_header_offset: int


class _ZipCryptoCipher:
    """实现传统 ZIP 密码加密算法。"""

    def __init__(self, password: bytes):
        """用密码初始化 ZipCrypto 三个密钥。"""
        self.key0 = 305419896
        self.key1 = 591751049
        self.key2 = 878082192
        for value in password:
            self._update_keys(value)

    def encrypt(self, data: bytes) -> bytes:
        """加密一段字节并持续更新密钥状态。"""
        output = bytearray()
        for plain_value in data:
            cipher_value = plain_value ^ self._decrypt_byte()
            self._update_keys(plain_value)
            output.append(cipher_value)
        return bytes(output)

    def _update_keys(self, value: int) -> None:
        """按明文字节更新 ZipCrypto 密钥。"""
        self.key0 = _crc32_byte(self.key0, value)
        self.key1 = (self.key1 + (self.key0 & 0xFF)) & 0xFFFFFFFF
        self.key1 = (self.key1 * 134775813 + 1) & 0xFFFFFFFF
        self.key2 = _crc32_byte(self.key2, self.key1 >> 24)

    def _decrypt_byte(self) -> int:
        """生成下一个 ZipCrypto 密钥流字节。"""
        temp = self.key2 | 2
        return ((temp * (temp ^ 1)) >> 8) & 0xFF


def create_encrypted_zip(source_dir: Path, archive_path: Path, password: str) -> Path:
    """把目录加密压缩为带密码的 ZIP 文件。"""
    source_dir = Path(source_dir)
    archive_path = Path(archive_path)
    if not source_dir.is_dir():
        raise ArchiveError(f"下载目录不存在：{source_dir}")

    files = [path for path in sorted(source_dir.rglob("*")) if path.is_file()]
    if not files:
        raise ArchiveError("下载目录为空，无法创建压缩包。")

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if archive_path.exists():
        archive_path.unlink()

    try:
        password_bytes = password.encode("utf-8")
        entries: list[_ZipEntry] = []
        with archive_path.open("wb") as zip_stream:
            for file_path in files:
                entries.append(
                    _write_encrypted_file(
                        zip_stream,
                        file_path,
                        _archive_name_for(file_path, source_dir),
                        password_bytes,
                    )
                )
            _write_central_directory(zip_stream, entries)
    except Exception as exc:
        if archive_path.exists():
            archive_path.unlink()
        raise ArchiveError(f"创建加密压缩包失败：{exc}") from exc

    return archive_path


def _archive_name_for(file_path: Path, source_dir: Path) -> str:
    """生成 ZIP 内部路径，并把章节目录扁平化为文件名前缀。"""
    relative_parts = file_path.relative_to(source_dir).parts
    if len(relative_parts) < 3:
        return Path(*relative_parts).as_posix()

    album_dir = relative_parts[0]
    chapter_prefix = _format_chapter_prefix(relative_parts[1])
    filename = "-".join(relative_parts[2:])
    return f"{album_dir}/{chapter_prefix}-{filename}"


def _format_chapter_prefix(chapter_dir: str) -> str:
    """把数字章节目录格式化为固定宽度前缀。"""
    if chapter_dir.isdigit():
        return f"{int(chapter_dir):03d}"
    return chapter_dir


def _write_encrypted_file(
    zip_stream,
    file_path: Path,
    arcname: str,
    password: bytes,
) -> _ZipEntry:
    """向 ZIP 输出流写入一个加密文件。"""
    data = file_path.read_bytes()
    compressed_data = _deflate(data)
    crc32 = binascii.crc32(data) & 0xFFFFFFFF
    encrypted_payload = _encrypt_payload(compressed_data, crc32, password)
    compressed_size = len(encrypted_payload)
    uncompressed_size = len(data)
    _ensure_zip32_size(compressed_size, "压缩后文件过大")
    _ensure_zip32_size(uncompressed_size, "原始文件过大")

    dos_time, dos_date = _dos_datetime(file_path.stat().st_mtime)
    encoded_name = arcname.encode("utf-8")
    local_header_offset = zip_stream.tell()
    zip_stream.write(
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            20,
            0x0801,
            8,
            dos_time,
            dos_date,
            crc32,
            compressed_size,
            uncompressed_size,
            len(encoded_name),
            0,
        )
    )
    zip_stream.write(encoded_name)
    zip_stream.write(encrypted_payload)
    return _ZipEntry(
        arcname=arcname,
        crc32=crc32,
        compressed_size=compressed_size,
        uncompressed_size=uncompressed_size,
        dos_time=dos_time,
        dos_date=dos_date,
        local_header_offset=local_header_offset,
    )


def _write_central_directory(zip_stream, entries: list[_ZipEntry]) -> None:
    """写入 ZIP 中央目录和结束记录。"""
    if len(entries) > 0xFFFF:
        raise ArchiveError("压缩包文件数量超过 ZIP32 限制。")

    central_directory_offset = zip_stream.tell()
    for entry in entries:
        encoded_name = entry.arcname.encode("utf-8")
        zip_stream.write(
            struct.pack(
                "<IHHHHHHIIIHHHHHII",
                0x02014B50,
                20,
                20,
                0x0801,
                8,
                entry.dos_time,
                entry.dos_date,
                entry.crc32,
                entry.compressed_size,
                entry.uncompressed_size,
                len(encoded_name),
                0,
                0,
                0,
                0,
                0,
                entry.local_header_offset,
            )
        )
        zip_stream.write(encoded_name)

    central_directory_size = zip_stream.tell() - central_directory_offset
    _ensure_zip32_size(central_directory_size, "中央目录过大")
    _ensure_zip32_size(central_directory_offset, "中央目录偏移过大")
    zip_stream.write(
        struct.pack(
            "<IHHHHIIH",
            0x06054B50,
            0,
            0,
            len(entries),
            len(entries),
            central_directory_size,
            central_directory_offset,
            0,
        )
    )


def _encrypt_payload(compressed_data: bytes, crc32: int, password: bytes) -> bytes:
    """生成 ZIP 加密头并加密压缩数据。"""
    cipher = _ZipCryptoCipher(password)
    check_byte = (crc32 >> 24) & 0xFF
    encryption_header = secrets.token_bytes(11) + bytes([check_byte])
    return cipher.encrypt(encryption_header) + cipher.encrypt(compressed_data)


def _deflate(data: bytes) -> bytes:
    """使用 ZIP 需要的 raw deflate 格式压缩数据。"""
    compressor = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=-15)
    return compressor.compress(data) + compressor.flush()


def _dos_datetime(timestamp: float) -> tuple[int, int]:
    """把文件时间戳转换为 ZIP DOS 日期时间。"""
    dt = time.localtime(timestamp)
    year = min(max(dt.tm_year, 1980), 2107)
    dos_time = (dt.tm_hour << 11) | (dt.tm_min << 5) | (dt.tm_sec // 2)
    dos_date = ((year - 1980) << 9) | (dt.tm_mon << 5) | dt.tm_mday
    return dos_time, dos_date


def _crc32_byte(current_crc: int, value: int) -> int:
    """按单个字节更新 CRC32。"""
    return (current_crc >> 8) ^ _CRC_TABLE[(current_crc ^ value) & 0xFF]


def _ensure_zip32_size(value: int, message: str) -> None:
    """确认当前实现支持的 ZIP32 大小限制没有被突破。"""
    if value > 0xFFFFFFFF:
        raise ArchiveError(message)


def _make_crc_table() -> tuple[int, ...]:
    """生成 ZipCrypto 使用的 CRC 查表。"""
    table = []
    for value in range(256):
        crc = value
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xEDB88320
            else:
                crc >>= 1
        table.append(crc)
    return tuple(table)


_CRC_TABLE = _make_crc_table()
