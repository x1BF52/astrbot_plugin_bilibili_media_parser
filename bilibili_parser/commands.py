"""Pure command parsing helpers for chat commands.

Kept free of AstrBot imports so the behavior can be unit tested directly.
"""

from __future__ import annotations

import re


def parse_summary_command(message: str, keyword: str) -> str | None:
    """Parse "视频总结 BV1xx411c7RD" style commands.

    Returns None when the message is not this command, and "" when the user
    sent the bare keyword (caller should show a usage hint).
    """
    if not keyword:
        return None
    value = str(message or "").strip()
    if not value:
        return None
    if value == keyword:
        return ""
    match = re.fullmatch(rf"{re.escape(keyword)}\s+(.+)", value, re.S)
    if not match:
        return None
    return match.group(1).strip()


def parse_auth_command(message: str, keyword: str) -> str | None:
    """Parse "B站登录 扫码/状态/刷新/退出/帮助" style admin commands.

    只认命令关键词本身或已知子命令，避免“B站登录不上了”这类普通聊天被误拦截。
    """
    if not keyword:
        return None
    value = str(message or "").strip()
    if not value or not value.startswith(keyword):
        return None
    rest = value[len(keyword) :].strip()
    if not rest or rest in {"帮助", "help", "Help"}:
        return "help"
    if rest in {"扫码", "登录", "login", "qr", "二维码"}:
        return "login"
    if rest in {"状态", "查看", "status"}:
        return "status"
    if rest in {"刷新", "续期", "refresh"}:
        return "refresh"
    if rest in {"退出", "登出", "清除", "注销", "logout"}:
        return "logout"
    return None


_SPACE_UID_RE = re.compile(
    r"(?:space\.bilibili\.com/|bilibili\.com/space/|bilibili://(?:space|user)/)(\d{1,20})",
    re.I,
)
_UID_PREFIX_RE = re.compile(r"^(?:uid|UID)\s*[:：]?\s*(\d{1,20})$")


def up_uid_from_target(target: str) -> int | None:
    """Extract a positive numeric UP-owner UID from bare digits, UID:123, or space URL."""
    text = str(target or "").strip()
    if not text:
        return None
    if text.isdigit():
        uid = int(text)
        return uid if uid > 0 else None
    prefix_match = _UID_PREFIX_RE.fullmatch(text)
    if prefix_match:
        uid = int(prefix_match.group(1))
        return uid if uid > 0 else None
    space_match = _SPACE_UID_RE.search(text)
    if space_match:
        uid = int(space_match.group(1))
        return uid if uid > 0 else None
    head = text.split()[0] if text.split() else ""
    if head and head != text:
        return up_uid_from_target(head)
    return None


def parse_up_monitor_command(
    message: str, keyword: str
) -> tuple[str, int | None] | None:
    """Parse "UP监控 订阅/取消/列表/清空/帮助" style commands.

    只认命令关键词本身或已知子命令，避免“UP监控怎么用啊”之类的普通聊天被误拦截。
    """
    if not keyword:
        return None
    value = str(message or "").strip()
    if not value or not value.startswith(keyword):
        return None
    rest = value[len(keyword) :].strip()
    if not rest or rest in {"帮助", "help", "Help"}:
        return "help", None
    if rest in {"列表", "查看", "状态", "list"}:
        return "list", None
    if rest in {"清空", "取消全部", "全部取消", "clear"}:
        return "clear", None
    for sub in ("订阅", "添加", "监控", "add"):
        if rest.startswith(sub):
            uid = up_uid_from_target(rest[len(sub) :].strip())
            return ("subscribe", uid) if uid is not None else ("help", None)
    for sub in ("取消", "删除", "移除", "del", "remove"):
        if rest.startswith(sub):
            uid = up_uid_from_target(rest[len(sub) :].strip())
            return ("unsubscribe", uid) if uid is not None else ("help", None)
    return None
