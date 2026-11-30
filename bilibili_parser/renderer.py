from __future__ import annotations

import base64
from functools import lru_cache
import html
import io
from datetime import datetime
from typing import Any, Mapping

from .models import VideoInfo


def format_count(value: int) -> str:
    value = max(int(value or 0), 0)
    if value < 10_000:
        return str(value)
    if value < 100_000_000:
        number = value / 10_000
        rendered = f"{number:.1f}".rstrip("0").rstrip(".")
        return f"{rendered}万"
    number = value / 100_000_000
    rendered = f"{number:.1f}".rstrip("0").rstrip(".")
    return f"{rendered}亿"


def format_duration(seconds: int) -> str:
    seconds = max(int(seconds or 0), 0)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _normalize_multiline(value: str) -> str:
    return "\n".join(line.strip() for line in value.strip().splitlines())


def _truncate(value: str, length: int) -> str:
    normalized = _normalize_multiline(value)
    if len(normalized) <= length:
        return normalized
    return normalized[: max(length - 1, 0)].rstrip() + "…"


def _has_meaningful_description(value: str) -> bool:
    """Return True only when the description has >1 char and isn't just dashes/punctuation."""
    stripped = str(value or "").strip()
    if len(stripped) <= 1:
        return False
    return bool(set(stripped) - set("-—_~·.。 \t\r\n"))


def _format_timestamp(ts: int) -> str:
    if not ts:
        return "未知时间"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "未知时间"


def build_card_context(
    video: VideoInfo,
    *,
    cover_src: str = "",
    avatar_src: str = "",
    comment_avatar_srcs: Mapping[str, str] | None = None,
    qr_src: str = "",
    current_page: int = 1,
) -> dict[str, Any]:
    published = _format_timestamp(video.published_at)
    stats = video.stats
    description = (
        _truncate(video.description, 520)
        if _has_meaningful_description(video.description)
        else ""
    )
    summary = _normalize_multiline(video.summary)
    comment_avatar_srcs = comment_avatar_srcs or {}
    part_limit = 10
    parts = (
        [
            {
                "index": str(page.index),
                "title": _escape(_truncate(page.title, 46) or "（未命名分 P）"),
                "duration": format_duration(page.duration),
            }
            for page in video.pages[:part_limit]
        ]
        if len(video.pages) > 1
        else []
    )
    parts_more = max(video.page_count - len(parts), 0) if parts else 0
    comment_contexts = []
    for comment in video.featured_comments:
        replies = [
            {
                "author_name": _escape(_truncate(reply.author_name, 42)),
                "author_initial": _escape(reply.author_name[:1] or "评"),
                "avatar_src": _escape(comment_avatar_srcs.get(reply.author_face_url, "")),
                "content": _escape(_truncate(reply.content, 180)),
                "like_count": format_count(reply.like_count),
                "location": _escape(reply.location),
            }
            for reply in comment.replies
        ]
        comment_contexts.append(
            {
                "author_name": _escape(_truncate(comment.author_name, 48)),
                "author_initial": _escape(comment.author_name[:1] or "评"),
                "avatar_src": _escape(
                    comment_avatar_srcs.get(comment.author_face_url, "")
                ),
                "content": _escape(_truncate(comment.content, 320)),
                "like_count": format_count(comment.like_count),
                "location": _escape(comment.location),
                "replies": replies,
            }
        )
    return {
        "title": _escape(video.title),
        "description": _escape(description),
        "cover_src": _escape(cover_src),
        "avatar_src": _escape(avatar_src),
        "owner_name": _escape(video.owner_name),
        "owner_mid": str(video.owner_mid),
        "bvid": _escape(video.bvid),
        "category": _escape(video.category or "视频"),
        "published_at": published,
        "duration": format_duration(video.duration),
        "page_count": str(video.page_count),
        "summary": _escape(summary),
        "summary_source": _escape(video.summary_source),
        "canonical_url": _escape(video.canonical_url),
        "qr_src": _escape(qr_src),
        "footer_class": "" if qr_src else "no-qr",
        "featured_comments": comment_contexts,
        "parts": parts,
        "parts_more": str(parts_more),
        "current_page": str(max(int(current_page or 1), 1)),
        "stats": [
            {"label": "播放", "value": format_count(stats.view)},
            {"label": "弹幕", "value": format_count(stats.danmaku)},
            {"label": "点赞", "value": format_count(stats.like)},
            {"label": "投币", "value": format_count(stats.coin)},
            {"label": "收藏", "value": format_count(stats.favorite)},
            {"label": "评论", "value": format_count(stats.reply)},
            {"label": "分享", "value": format_count(stats.share)},
        ],
    }


def build_text_fallback(video: VideoInfo) -> str:
    stats = video.stats
    lines = [
        f"【B站视频】{video.title}",
        f"UP主：{video.owner_name}  |  时长：{format_duration(video.duration)}",
        (
            f"播放 {format_count(stats.view)}  点赞 {format_count(stats.like)}  "
            f"投币 {format_count(stats.coin)}  收藏 {format_count(stats.favorite)}"
        ),
    ]
    if video.summary:
        lines.extend(
            [f"AI概要（{video.summary_source}）：", _normalize_multiline(video.summary)]
        )
    elif _has_meaningful_description(video.description):
        lines.extend(["简介：", _truncate(video.description, 360)])
    for comment in video.featured_comments:
        lines.extend([f"前排评论 · {comment.author_name}：", _truncate(comment.content, 240)])
        for reply in comment.replies:
            lines.append(f"回复 · {reply.author_name}：{_truncate(reply.content, 160)}")
    return "\n".join(lines)


@lru_cache(maxsize=256)
def make_qr_data_uri(text: str) -> str:
    try:
        import qrcode

        qr = qrcode.QRCode(version=None, box_size=6, border=2)
        qr.add_data(text)
        qr.make(fit=True)
        image = qr.make_image(fill_color="#111111", back_color="#ffffff")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
    except Exception:
        return ""
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
