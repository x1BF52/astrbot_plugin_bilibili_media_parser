from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Iterator, Literal
from urllib.parse import unquote, urlparse


ReferenceKind = Literal[
    "bvid",
    "aid",
    "auid",
    "article",
    "live",
    "dynamic",
    "ep",
    "ss",
    "user",
    "favlist",
    "season",
    "url",
    "title_search",
]

_BVID_RE = re.compile(r"(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])", re.I)
_AID_RE = re.compile(r"(?<![0-9A-Za-z])av(\d{1,20})(?!\d)", re.I)
_AUID_RE = re.compile(r"(?<![0-9A-Za-z])au(\d{1,20})(?!\d)", re.I)
_BILI_URI_RE = re.compile(
    r"bilibili://"
    r"(video|live|opus|article|audio|dynamic|bangumi|space|user|favlist|medialist)"
    r"/([^\s/?#]+(?:/[^\s/?#]+)*)",
    re.I,
)
_URL_RE = re.compile(
    r"(?:(?:https?):?//)?(?:"
    r"(?:www\.|m\.|space\.)?bilibili\.com/[^\s<>\"']+"
    r"|live\.bilibili\.com/[^\s<>\"']+"
    r"|t\.bilibili\.com/[^\s<>\"']+"
    r"|b23\.tv/[^\s<>\"']+"
    r"|(?:www\.)?bili2233\.cn/[^\s<>\"']+"
    r")",
    re.I,
)
# 只按全角标点/括号切词：这些字符永远不会出现在 B 站 URL 里，切词可以
# 让多个链接各自独立识别，同时不破坏半角字符组成的 URL。
_TOKEN_SPLIT_RE = re.compile(
    r"[\s【】「」『』《》〈〉（）　“”‘’…—·，。、；：！？]+"
)
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_TRAILING_PUNCTUATION = "。，、；：！？,.!?:;)]}〉》」』】"
# 视频链接可选的分 P 选择参数，如 video/BV1xx?p=2。
_PAGE_PARAM_RE = re.compile(r"[?&]p=(\d{1,4})", re.I)


@dataclass(frozen=True, slots=True)
class VideoReference:
    kind: ReferenceKind
    value: str
    source: str = "message"
    page: int = 1

    @property
    def hint_key(self) -> str:
        if self.kind == "aid":
            return f"av{self.value}"
        if self.kind == "article":
            return f"cv{self.value}"
        if self.kind == "live":
            return f"live{self.value}"
        if self.kind == "dynamic":
            return f"opus{self.value}"
        if self.kind == "ep":
            return f"ep{self.value}"
        if self.kind == "ss":
            return f"ss{self.value}"
        if self.kind == "user":
            return f"uid{self.value}"
        if self.kind == "favlist":
            return f"fav{self.value}"
        if self.kind == "season":
            return f"season{self.value}"
        if self.kind == "title_search":
            return f"title:{self.value}"
        return self.value


def _page_after(text: str, start: int, *, limit: int = 160) -> int:
    """Read an optional ``?p=N`` part selector right after a video reference.

    只在匹配位置附近查找，避免一条消息里多个链接时把别处的 p= 值串到当前视频上。
    """
    tail = text[start : start + limit]
    tail = re.split(r"[\s【】「」『』（）　]", tail, maxsplit=1)[0]
    match = _PAGE_PARAM_RE.search(tail)
    if not match:
        return 1
    return max(int(match.group(1)), 1)


def _decode_text(value: str) -> str:
    decoded = value
    for _ in range(3):
        previous = decoded
        decoded = html.unescape(decoded).replace("\\/", "/")
        decoded = _UNICODE_ESCAPE_RE.sub(
            lambda match: chr(int(match.group(1), 16)), decoded
        )
        try:
            decoded = unquote(decoded)
        except (UnicodeDecodeError, ValueError):
            pass
        if decoded == previous:
            break
    return decoded


def _iter_strings(value: Any, *, depth: int = 0, seen: set[int] | None = None) -> Iterator[str]:
    if value is None or depth > 7:
        return
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, (bytes, bytearray)):
        yield bytes(value).decode("utf-8", errors="ignore")
        return
    if isinstance(value, (int, float, bool)):
        return

    if seen is None:
        seen = set()
    object_id = id(value)
    if object_id in seen:
        return
    seen.add(object_id)

    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(item, depth=depth + 1, seen=seen)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _iter_strings(item, depth=depth + 1, seen=seen)
        return

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            yield from _iter_strings(model_dump(), depth=depth + 1, seen=seen)
            return
        except Exception:
            pass

    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, dict):
        yield from _iter_strings(attributes, depth=depth + 1, seen=seen)

    # 兼容 dataclass(slots=True) / 普通 __slots__ 消息组件对象。
    for cls in type(value).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if slot.startswith("__"):
                continue
            try:
                slot_val = getattr(value, slot)
            except AttributeError:
                continue
            yield from _iter_strings(slot_val, depth=depth + 1, seen=seen)


def _reference_from_uri(
    scheme: str, value: str, source: str
) -> VideoReference | None:
    scheme = scheme.lower()
    if scheme == "live":
        return VideoReference("live", value, source)
    if scheme in {"opus", "dynamic"}:
        return VideoReference("dynamic", value, source)
    if scheme in {"space", "user"}:
        # 分享 URI 可能带子页后缀，如 bilibili://space/12345/video。
        uid_match = re.match(r"(\d{1,20})", value)
        if uid_match:
            return VideoReference("user", uid_match.group(1), source)
        return None
    if scheme in {"favlist", "medialist"}:
        # 收藏夹/合集分享 URI：值可能是 {uid}:{fid}、ml{fid} 或纯 fid，
        # 取最后一段数字作为收藏夹编号。
        numbers = re.findall(r"\d{1,20}", value)
        if numbers:
            return VideoReference("favlist", numbers[-1], source)
        return None
    if scheme == "bangumi":
        # bilibili://bangumi/play/ep123、bilibili://bangumi/season/ss456 等。
        ep_match = re.search(r"ep(\d{1,20})", value, re.I)
        if ep_match:
            return VideoReference("ep", ep_match.group(1), source)
        ss_match = re.search(r"ss(\d{1,20})", value, re.I)
        if ss_match:
            return VideoReference("ss", ss_match.group(1), source)
        if value.isdigit():
            return VideoReference("ss", value, source)
        return None
    if scheme == "audio":
        if value.lower().startswith("au"):
            return VideoReference("auid", value[2:], source)
        return VideoReference("auid", value, source)
    if value.lower().startswith("cv"):
        return VideoReference("article", value[2:], source)
    if value.lower().startswith("bv"):
        return VideoReference("bvid", "BV" + value[2:], source)
    return VideoReference("aid", value, source)


def _reference_from_text(value: str, source: str) -> VideoReference | None:
    text = _decode_text(value)

    uri_match = _BILI_URI_RE.search(text)
    if uri_match:
        reference = _reference_from_uri(
            uri_match.group(1), uri_match.group(2), source
        )
        if reference is not None:
            return reference

    bvid_match = _BVID_RE.search(text)
    if bvid_match:
        bvid = bvid_match.group(0)
        return VideoReference(
            "bvid", "BV" + bvid[2:], source, _page_after(text, bvid_match.end())
        )

    aid_match = _AID_RE.search(text)
    if aid_match:
        return VideoReference(
            "aid", aid_match.group(1), source, _page_after(text, aid_match.end())
        )

    auid_match = _AUID_RE.search(text)
    if auid_match:
        return VideoReference("auid", auid_match.group(1), source)

    url_match = _URL_RE.search(text)
    if not url_match:
        return None
    url = url_match.group(0).rstrip(_TRAILING_PUNCTUATION)
    if url.startswith("//"):
        url = "https:" + url
    elif not re.match(r"https?://", url, re.I):
        url = "https://" + url
    elif url.lower().startswith("http://"):
        url = "https://" + url[7:]

    # Detect content-type URLs before falling through to the generic handler.
    # Order matters: audio/read/opus paths are on www.bilibili.com, live/t are
    # separate hosts; each pattern is specific enough to avoid ambiguity.
    audio_au_match = re.search(
        r"(?:www\.|m\.)?bilibili\.com/audio/au(\d{1,20})",
        url,
        re.I,
    )
    if audio_au_match:
        return VideoReference("auid", audio_au_match.group(1), source)

    article_match = re.search(
        r"(?:www\.|m\.)?bilibili\.com/read/cv(\d{1,20})",
        url,
        re.I,
    )
    if article_match:
        return VideoReference("article", article_match.group(1), source)

    opus_match = re.search(
        r"(?:www\.|m\.)?bilibili\.com/opus/(\d{1,20})",
        url,
        re.I,
    )
    if opus_match:
        return VideoReference("dynamic", opus_match.group(1), source)

    t_bili_match = re.search(r"t\.bilibili\.com/(\d{1,20})", url, re.I)
    if t_bili_match:
        return VideoReference("dynamic", t_bili_match.group(1), source)

    live_match = re.search(
        r"live\.bilibili\.com/(?:h5/|blanc/|popup/)?(\d{1,20})", url, re.I
    )
    if live_match:
        return VideoReference("live", live_match.group(1), source)

    bangumi_ep_match = re.search(
        r"bilibili\.com/bangumi/play/ep(\d{1,20})", url, re.I
    )
    if bangumi_ep_match:
        return VideoReference("ep", bangumi_ep_match.group(1), source)

    bangumi_ss_match = re.search(
        r"bilibili\.com/bangumi/play/ss(\d{1,20})", url, re.I
    )
    if bangumi_ss_match:
        return VideoReference("ss", bangumi_ss_match.group(1), source)

    # 带 BV 的 space 链接在更早的正则分支已经命中，这里只会收到空间主页。
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path
        query = parsed.query
    except ValueError:
        return None

    if host == "space.bilibili.com" or (
        host in {"www.bilibili.com", "m.bilibili.com"}
        and path.startswith("/space/")
    ):
        # space.bilibili.com/{uid}、/{uid}/video（投稿）、/{uid}/dynamic（动态）
        # 都指向同一位 UP 主，统一解析成用户名片；
        # /{uid}/favlist?fid=123 是收藏夹；
        # /{uid}/channel/collectiondetail?sid=456 是合集，两者有独立含义。
        segments = [part for part in path.split("/") if part]
        if segments and segments[0].lower() == "space":
            segments = segments[1:]
        uid = segments[0] if segments and segments[0].isdigit() else ""
        section = segments[1].lower() if uid and len(segments) > 1 else ""
        if uid and section in {"", "video", "dynamic", "index"}:
            return VideoReference("user", uid, source)
        if uid and section in {"favlist", "favlistdetail"}:
            fid_match = re.search(r"(?:^|&)fid=(\d{1,20})", query)
            if fid_match:
                return VideoReference(
                    "favlist", f"{uid}:{fid_match.group(1)}", source
                )
            return None
        if uid and section == "channel" and len(segments) > 2:
            if segments[2].lower() in {"collectiondetail", "seriesdetail"}:
                sid_match = re.search(r"(?:^|&)sid=(\d{1,20})", query)
                if sid_match:
                    return VideoReference(
                        "season", f"{uid}:{sid_match.group(1)}", source
                    )
            return None
        # 其他子页（相册、追番等）没有稳定含义，忽略。
        return None

    if host in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}:
        # 新版合集分享：www.bilibili.com/list/{uid}?sid=456。
        if path.startswith("/list/"):
            segments = [part for part in path.split("/") if part]
            uid = segments[1] if len(segments) > 1 and segments[1].isdigit() else ""
            sid_match = re.search(r"(?:^|&)sid=(\d{1,20})", query)
            if uid and sid_match:
                return VideoReference("season", f"{uid}:{sid_match.group(1)}", source)
            return None
        # 旧版收藏夹分享：bilibili.com/medialist/play/ml123456。
        if path.startswith("/medialist/play/"):
            ml_match = re.search(r"ml(\d{1,20})", path, re.I)
            if ml_match:
                return VideoReference("favlist", ml_match.group(1), source)
            return None

    return VideoReference("url", url, source)


def extract_video_reference(*payloads: Any) -> VideoReference | None:
    """Find the first video reference in text, components, or raw adapter JSON."""
    for index, payload in enumerate(payloads):
        source = "message" if index == 0 else "raw_message"
        for value in _iter_strings(payload):
            reference = _reference_from_text(value, source)
            if reference:
                return reference

            # Some OneBot JSON components keep the mini-app payload as JSON text.
            stripped = value.strip()
            if stripped.startswith(("{", "[")):
                try:
                    decoded = json.loads(stripped)
                except (json.JSONDecodeError, TypeError):
                    continue
                for nested in _iter_strings(decoded):
                    reference = _reference_from_text(nested, "mini_program")
                    if reference:
                        return reference
    return None


def _collect_references_from_string(
    value: str,
    source: str,
    references: list[VideoReference],
    seen: set[tuple[str, str]],
) -> None:
    stripped = value.strip()
    if stripped.startswith(("{", "[")):
        try:
            decoded = json.loads(stripped)
        except (json.JSONDecodeError, TypeError):
            decoded = None
        if decoded is not None:
            for nested in _iter_strings(decoded):
                _collect_references_from_string(
                    nested, "mini_program", references, seen
                )
            return

    for token in _TOKEN_SPLIT_RE.split(_decode_text(value)):
        reference = _reference_from_text(token, source)
        if reference is None:
            continue
        key = (reference.kind, reference.value)
        if key in seen:
            continue
        seen.add(key)
        references.append(reference)


def extract_video_references(*payloads: Any) -> list[VideoReference]:
    """Find every distinct Bilibili reference, in order of first appearance."""
    references: list[VideoReference] = []
    seen: set[tuple[str, str]] = set()
    for payload in payloads:
        for value in _iter_strings(payload):
            _collect_references_from_string(value, "message", references, seen)
    return references


_BILIBILI_CARD_SOURCES = frozenset({"哔哩哔哩", "bilibili", "b站"})
_BILIBILI_MINIAPP_APPID = "1109937557"
_BILIBILI_MINIAPP_LOGO_TOKEN = "432b76be3a548fc128acaa6c1ec90131"
_CARD_FIELD_RE = re.compile(r"^\s*([A-Za-z_]+|摘要)\s*[:：]\s*(.+?)\s*$")
_MINIAPP_PROMPT_PREFIX_RE = re.compile(r"^\s*\[QQ小程序\]\s*", re.IGNORECASE)


def _is_bilibili_source(value: str) -> bool:
    normalized = str(value or "").strip().lower()
    return normalized in _BILIBILI_CARD_SOURCES or "哔哩哔哩" in normalized


def _extract_title_from_card_text(text: str) -> str | None:
    """Parse AstrBot/qq_official formatted QQ mini-program card summaries."""
    if not text:
        return None
    has_card_marker = (
        "[卡片消息]" in text
        or "[QQ小程序]" in text
        or _BILIBILI_MINIAPP_LOGO_TOKEN in text
    )
    if not has_card_marker:
        return None

    fields: dict[str, str] = {}
    for line in text.splitlines():
        match = _CARD_FIELD_RE.match(line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        val = match.group(2).strip()
        if val and key not in fields:
            fields[key] = val

    is_bili = (
        _is_bilibili_source(fields.get("source", ""))
        or _BILIBILI_MINIAPP_LOGO_TOKEN in fields.get("source_logo", "")
    )
    if not is_bili:
        return None

    for candidate_key in ("title", "desc"):
        candidate = fields.get(candidate_key, "").strip()
        if candidate and not _is_bilibili_source(candidate):
            return candidate

    summary = fields.get("摘要", "")
    if summary:
        stripped = _MINIAPP_PROMPT_PREFIX_RE.sub("", summary).strip()
        if stripped and not _is_bilibili_source(stripped):
            return stripped
    return None


def _extract_title_from_card_dict(
    data: Any, *, depth: int = 0, seen: set[int] | None = None
) -> str | None:
    """Extract a video title from structured QQ mini-program JSON/dict payloads."""
    if data is None or depth > 7:
        return None
    if seen is None:
        seen = set()
    obj_id = id(data)
    if obj_id in seen:
        return None
    seen.add(obj_id)

    if isinstance(data, str):
        stripped = data.strip()
        if stripped.startswith(("{", "[")):
            try:
                decoded = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                return _extract_title_from_card_text(data)
            return _extract_title_from_card_dict(decoded, depth=depth + 1, seen=seen)
        return _extract_title_from_card_text(data)

    if isinstance(data, dict):
        # 1) QQ 小程序标准结构：meta.detail_1 (appid=1109937557 / title=哔哩哔哩, desc=视频标题)
        appid = str(data.get("appid") or "").strip()
        title = str(data.get("title") or "").strip()
        desc = str(data.get("desc") or "").strip()
        source = str(data.get("source") or "").strip()
        icon = str(data.get("icon") or data.get("source_logo") or "").strip()

        if appid == _BILIBILI_MINIAPP_APPID or _BILIBILI_MINIAPP_LOGO_TOKEN in icon:
            if desc and not _is_bilibili_source(desc):
                return desc
            if title and not _is_bilibili_source(title):
                return title

        if _is_bilibili_source(source) and (title or desc):
            candidate = title if (title and not _is_bilibili_source(title)) else desc
            if candidate and not _is_bilibili_source(candidate):
                return candidate

        if _is_bilibili_source(title) and desc and not _is_bilibili_source(desc):
            return desc

        # 2) prompt 兜底（如 app=com.tencent.miniapp_01 时顶层有 prompt="[QQ小程序]标题"）
        for item in data.values():
            found = _extract_title_from_card_dict(item, depth=depth + 1, seen=seen)
            if found:
                return found

        prompt = str(data.get("prompt") or "").strip()
        if prompt and _MINIAPP_PROMPT_PREFIX_RE.match(prompt):
            raw_json = json.dumps(data, ensure_ascii=False)
            if (
                _BILIBILI_MINIAPP_APPID in raw_json
                or "哔哩哔哩" in raw_json
                or _BILIBILI_MINIAPP_LOGO_TOKEN in raw_json
            ):
                stripped = _MINIAPP_PROMPT_PREFIX_RE.sub("", prompt).strip()
                if stripped and not _is_bilibili_source(stripped):
                    return stripped
        return None

    if isinstance(data, (list, tuple)):
        for item in data:
            found = _extract_title_from_card_dict(item, depth=depth + 1, seen=seen)
            if found:
                return found
        return None

    model_dump = getattr(data, "model_dump", None)
    if callable(model_dump):
        try:
            return _extract_title_from_card_dict(
                model_dump(), depth=depth + 1, seen=seen
            )
        except Exception:
            pass

    attributes = getattr(data, "__dict__", None)
    if isinstance(attributes, dict):
        found = _extract_title_from_card_dict(attributes, depth=depth + 1, seen=seen)
        if found:
            return found

    for cls in type(data).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if slot.startswith("__"):
                continue
            try:
                slot_val = getattr(data, slot)
            except AttributeError:
                continue
            found = _extract_title_from_card_dict(slot_val, depth=depth + 1, seen=seen)
            if found:
                return found
    return None


def extract_bilibili_card_title(*payloads: Any) -> str | None:
    """Extract video title from a URL-less Bilibili QQ mini-program card.

    QQ 官方机器人（qq_official）收到的 B 站小程序卡片通常不包含 b23.tv / BV 链接，
    只提供 source=哔哩哔哩 和 title=<视频标题>。本函数仅识别带有明确卡片特征的
    B 站小程序消息，避免误触发普通聊天。
    """
    for payload in payloads:
        found = _extract_title_from_card_dict(payload)
        if found:
            return found
    return None

