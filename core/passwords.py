import secrets
import string


_PASSWORD_ALPHABET = string.ascii_lowercase + string.digits


def generate_password(length: int = 8) -> str:
    """生成指定长度的小写英文和数字密码。"""
    if length < 1:
        raise ValueError("密码长度必须大于 0")
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))
