import re


_PLAIN_ID_RE = re.compile(r"^\d+$")
_JM_ID_RE = re.compile(r"^jm\s*(\d+)$", re.IGNORECASE)
_ALBUM_URL_RE = re.compile(r"/album/(\d+)(?:[/?#].*)?$", re.IGNORECASE)


def extract_album_id(raw_text: str | None) -> str | None:
    """从命令参数中提取 JM 漫画编号。"""
    if raw_text is None:
        return None

    text = raw_text.strip()
    if not text:
        return None

    if _PLAIN_ID_RE.fullmatch(text):
        return text

    jm_match = _JM_ID_RE.fullmatch(text)
    if jm_match:
        return jm_match.group(1)

    url_match = _ALBUM_URL_RE.search(text)
    if url_match:
        return url_match.group(1)

    return None
