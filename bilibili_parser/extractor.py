from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Iterator, Literal
from urllib.parse import unquote, urlparse

ReferenceKind = Literal["bvid", "aid", "url", "title_search"]

_BVID_RE = re.compile(r"(?<![0-9A-Za-z_])(?:BV|bv)1[0-9A-Za-z]{9}(?![0-9A-Za-z_])")
_AID_RE = re.compile(r"(?<![0-9A-Za-z_])av(\d{2,12})(?![0-9A-Za-z])", re.I)
_HTTP_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_BILI_HOSTS = frozenset({"bilibili.com", "b23.tv", "bili2233.cn"})

# 引用消息、媒体附件、艾特等非正文/元信息组件一律跳过，避免群友引用旧卡片、旧链接或图片时误触发。
_IGNORED_COMPONENT_TYPES = frozenset(
    {
        "reply",
        "image",
        "at",
        "face",
        "record",
        "video",
        "file",
        "poke",
        "forward",
        "node",
        "nodes",
    }
)
# OneBot / QQ 官方适配器原始对象中承载引用消息、平台 ID 或媒体 URL 的字段。
_IGNORED_CONTAINER_FIELDS = frozenset(
    {
        "msg_elements",
        "message_reference",
        "reply",
        "reply_message",
        "quote",
        "quoted_message",
        "quoted",
        "raw_data",
        "attachments",
        "mentions",
        "author",
        "sender",
        "id",
        "message_id",
        "msg_id",
        "msg_seq",
        "event_id",
        "group_openid",
        "member_openid",
        "user_openid",
        "channel_id",
        "guild_id",
        "user_id",
        "group_id",
        "self_id",
        "operator_id",
        "timestamp",
        "message_scene",
        "ext",
        "msg_idx",
    }
)
_IGNORED_LINK_SCAN_FIELDS = _IGNORED_CONTAINER_FIELDS | frozenset(
    {"preview", "source_logo", "icon", "avatar", "cover"}
)
_BILI_URI_RE = re.compile(
    r"bilibili://video/([^\s/?#]+(?:/[^\s/?#]+)*)",
    re.I,
)
_URL_RE = re.compile(
    r"(?:(?:https?):?//)?(?:"
    r"(?:www\.|m\.)?bilibili\.com/video/[^\s<>\"']+"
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

_NON_VIDEO_PATH_PREFIXES = (
    "/read/",
    "/opus/",
    "/audio/",
    "/bangumi/",
    "/space/",
    "/list/",
    "/medialist/",
)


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
        if self.kind == "title_search":
            return f"title:{self.value}"
        return self.value


def is_non_video_bilibili_url(url: str) -> bool:
    """Return True when a Bilibili URL clearly points to non-video content."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if host in {"live.bilibili.com", "t.bilibili.com", "space.bilibili.com"}:
        return True
    if host in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}:
        return any(path.startswith(prefix) for prefix in _NON_VIDEO_PATH_PREFIXES)
    return False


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


def _component_type_name(value: Any) -> str:
    comp_type = getattr(value, "type", None)
    if comp_type is not None:
        raw = getattr(comp_type, "value", comp_type)
        normalized = str(raw or "").strip().lower()
        if "." in normalized:
            normalized = normalized.rsplit(".", 1)[-1]
        if normalized:
            return normalized
    if isinstance(value, dict):
        raw = value.get("type")
        if isinstance(raw, str):
            return raw.strip().lower()
    return type(value).__name__.strip().lower()


def is_ignored_component(value: Any) -> bool:
    """Return True for Reply/Image/At/etc. components that must not trigger parsing."""
    if value is None or isinstance(value, (str, bytes, bytearray, int, float, bool, list, tuple, set, frozenset)):
        return False
    return _component_type_name(value) in _IGNORED_COMPONENT_TYPES


def is_plain_or_card_component(value: Any) -> bool:
    """Return True when a message component carries user text or card JSON."""
    if is_ignored_component(value):
        return False
    return _component_type_name(value) in {"plain", "json", "share", "unknown"}


def _mask_non_bilibili_urls(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        try:
            host = (urlparse(raw_url).hostname or "").lower()
        except ValueError:
            return " "
        if host in _BILI_HOSTS or host.endswith(".bilibili.com"):
            return raw_url
        return " "

    return _HTTP_URL_RE.sub(replace, text)


def _iter_strings(
    value: Any, *, depth: int = 0, seen: set[int] | None = None
) -> Iterator[str]:
    if value is None or depth > 7 or is_ignored_component(value):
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
            if isinstance(key, str) and key.lower() in _IGNORED_LINK_SCAN_FIELDS:
                continue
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
            if slot.startswith("__") or slot.lower() in _IGNORED_LINK_SCAN_FIELDS:
                continue
            try:
                slot_val = getattr(value, slot)
            except AttributeError:
                continue
            yield from _iter_strings(slot_val, depth=depth + 1, seen=seen)


def _reference_from_text(value: str, source: str) -> VideoReference | None:
    text = _mask_non_bilibili_urls(_decode_text(value))

    uri_match = _BILI_URI_RE.search(text)
    if uri_match:
        uri_value = uri_match.group(1)
        if uri_value.lower().startswith("bv"):
            return VideoReference("bvid", "BV" + uri_value[2:], source)
        if uri_value.isdigit():
            return VideoReference("aid", uri_value, source)
        return None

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
    """Find every distinct Bilibili video reference, in order of first appearance."""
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
    if data is None or depth > 7 or is_ignored_component(data):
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

        for key, item in data.items():
            if isinstance(key, str) and key.lower() in _IGNORED_CONTAINER_FIELDS:
                continue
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
        filtered_attrs = {
            k: v
            for k, v in attributes.items()
            if not (isinstance(k, str) and k.lower() in _IGNORED_CONTAINER_FIELDS)
        }
        found = _extract_title_from_card_dict(filtered_attrs, depth=depth + 1, seen=seen)
        if found:
            return found

    for cls in type(data).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if slot.startswith("__") or slot.lower() in _IGNORED_CONTAINER_FIELDS:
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
