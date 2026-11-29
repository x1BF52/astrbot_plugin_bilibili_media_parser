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
