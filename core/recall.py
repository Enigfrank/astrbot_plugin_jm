"""QQ OneBot 文件消息的延迟撤回支持。"""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class OneBotFileSendResult:
    """记录 OneBot 文件发送结果及可选的消息 ID。"""

    message_id: str | int | None


async def send_onebot_file(event: Any, archive_path: Path) -> OneBotFileSendResult | None:
    """直接发送 QQ OneBot 文件并返回可用于撤回的消息 ID。"""
    bot = getattr(event, "bot", None)
    if bot is None:
        return None

    group_id = _get_event_id(event, "get_group_id")
    target_id = group_id or _get_event_id(event, "get_sender_id")
    if not target_id.isdigit():
        return None

    payload = [
        {
            "type": "file",
            "data": {
                "name": archive_path.name,
                "file": archive_path.resolve().as_uri(),
            },
        }
    ]
    routing_params = _get_routing_params(event)
    if group_id:
        sender = getattr(bot, "send_group_msg", None)
        if not callable(sender):
            return None
        response = await sender(
            group_id=int(group_id),
            message=payload,
            **routing_params,
        )
    else:
        sender = getattr(bot, "send_private_msg", None)
        if not callable(sender):
            return None
        response = await sender(
            user_id=int(target_id),
            message=payload,
            **routing_params,
        )

    return OneBotFileSendResult(message_id=_extract_message_id(response))


async def revoke_onebot_message_after_delay(
    event: Any,
    message_id: str | int,
    delay_seconds: int,
) -> None:
    """等待指定时间后调用 OneBot 删除指定消息。"""
    await asyncio.sleep(delay_seconds)
    bot = getattr(event, "bot", None)
    delete_message = getattr(bot, "delete_msg", None)
    if not callable(delete_message):
        raise RuntimeError("当前 OneBot 适配器不支持 delete_msg")
    await delete_message(message_id=message_id)


def _get_event_id(event: Any, method_name: str) -> str:
    """安全读取事件的群号或发送者 ID。"""
    method = getattr(event, method_name, None)
    if not callable(method):
        return ""
    try:
        return str(method() or "").strip()
    except Exception:
        return ""


def _get_routing_params(event: Any) -> dict[str, object]:
    """从 OneBot 原始事件中提取可选 self_id 路由参数。"""
    message_obj = getattr(event, "message_obj", None)
    raw_message = getattr(message_obj, "raw_message", None)
    get_value = getattr(raw_message, "get", None)
    if not callable(get_value):
        return {}
    self_id = get_value("self_id")
    return {"self_id": self_id} if self_id else {}


def _extract_message_id(response: object) -> str | int | None:
    """兼容提取 OneBot 动作响应中的 message_id。"""
    if isinstance(response, dict):
        message_id = response.get("message_id")
        if message_id is not None:
            return message_id
        data = response.get("data")
        if isinstance(data, dict):
            return data.get("message_id")
    return getattr(response, "message_id", None)
