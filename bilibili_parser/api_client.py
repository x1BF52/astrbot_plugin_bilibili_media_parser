from __future__ import annotations

import asyncio
import base64
from difflib import SequenceMatcher
import html
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit

import aiohttp
from PIL import Image, ImageOps

from .auth import clean_cookie_value
from .cache import AsyncTTLCache
from .extractor import (
    VideoReference,
    extract_video_reference,
    is_non_video_bilibili_url,
)
from .models import (
    CommentReply,
    FeaturedComment,
    VideoInfo,
    video_from_view_data,
)
from .up_monitor import UpVideoBrief
from .wbi import mixin_key_from_urls, sign_wbi_params

API_BASE = "https://api.bilibili.com"
_SHORT_HOSTS = {"b23.tv", "bili2233.cn", "www.bili2233.cn"}
_PAGE_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
_IMAGE_HOST_SUFFIXES = (".hdslb.com", ".bilibili.com")
_SUBTITLE_HOST_SUFFIXES = (".hdslb.com", ".bilibili.com")

logger = logging.getLogger(__name__)

_VIDEO_KINDS = frozenset({"bvid", "aid"})


class BilibiliApiError(RuntimeError):
    pass


class NonVideoBilibiliError(BilibiliApiError):
    """Raised when a resolved Bilibili link points to non-video content."""


@dataclass(frozen=True, slots=True)
class ResolvedVideo:
    kind: str
    value: str

    @property
    def canonical_id(self) -> str:
        if self.kind == "bvid":
            return self.value
        if self.kind == "aid":
            return f"av{self.value}"
        return self.value


_META_TAG_RE = re.compile(
    r"<meta[^>]*\b(?:property|name)=[\"']([^\"']*)[\"'][^>]*>",
    re.I,
)
_META_ATTR_RE = re.compile(r"\b(property|name|content)=[\"']([^\"']*)[\"']", re.I)


def _extract_meta_urls(body: str, names: tuple[str, ...]) -> list[str]:
    """Collect the content of matching <meta property/name> tags."""
    wanted = {name.lower() for name in names}
    urls: list[str] = []
    for tag in _META_TAG_RE.finditer(body):
        attrs = _META_ATTR_RE.findall(tag.group(0))
        for idx, (attr_name, attr_value) in enumerate(attrs):
            if attr_name.lower() == "content":
                continue
            if attr_value.lower() not in wanted:
                continue
            if idx + 1 < len(attrs) and attrs[idx + 1][0].lower() == "content":
                urls.append(attrs[idx + 1][1])
            elif idx > 0 and attrs[idx - 1][0].lower() == "content":
                urls.append(attrs[idx - 1][1])
    return urls


def _extract_initial_state(body: str) -> dict[str, Any] | None:
    """Parse window.__INITIAL_STATE__ JSON with a brace-balance scan."""
    marker = "window.__INITIAL_STATE__"
    position = body.find(marker)
    if position < 0:
        return None
    start = body.find("{", position)
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(body)):
        char = body[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    decoded = json.loads(body[start : index + 1])
                except json.JSONDecodeError:
                    return None
                return decoded if isinstance(decoded, dict) else None
    return None


def _embedded_reference(body: str) -> VideoReference | None:
    """Prefer structured page metadata over scanning the whole HTML."""
    for meta_url in _extract_meta_urls(body, ("og:video", "og:url")):
        direct = extract_video_reference(meta_url)
        if direct and direct.kind in _VIDEO_KINDS:
            return direct
        normalized_meta = (
            f"https:{meta_url}" if meta_url.startswith("//") else meta_url
        )
        if is_non_video_bilibili_url(normalized_meta):
            raise NonVideoBilibiliError("该 B 站链接不是视频内容")
    initial_state = _extract_initial_state(body)
    if isinstance(initial_state, dict):
        video_data = initial_state.get("videoData")
        if isinstance(video_data, dict):
            bvid = str(video_data.get("bvid") or "").strip()
            if re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
                return VideoReference("bvid", bvid)
            aid = str(video_data.get("aid") or "").strip()
            if aid:
                return VideoReference("aid", aid)
    return None


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_NORM_STRIP_RE = re.compile(r'[\s“”‘’"\'「」『』【】《》]+')
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.{3,}|…+)\s*$")


def _clean_search_title(raw: str) -> str:
    return html.unescape(_HTML_TAG_RE.sub("", str(raw or ""))).strip()


def _normalize_title_for_match(title: str) -> str:
    return _TITLE_NORM_STRIP_RE.sub("", title).lower()


def _pick_best_video_search_match(
    query_title: str, items: list[Any]
) -> str | None:
    """Pick the most likely BVID from Bilibili video search results."""
    clean_query = str(query_title or "").strip()
    if not clean_query:
        return None
    truncated = bool(_TRAILING_ELLIPSIS_RE.search(clean_query))
    query_without_ellipsis = _TRAILING_ELLIPSIS_RE.sub("", clean_query).strip()
    norm_query = _normalize_title_for_match(query_without_ellipsis or clean_query)
    if not norm_query:
        return None

    best_score: tuple[float, float, int] | None = None
    best_bvid: str | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        bvid = str(item.get("bvid") or "").strip()
        if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
            continue
        candidate_title = _clean_search_title(item.get("title") or "")
        if not candidate_title:
            continue
        norm_candidate = _normalize_title_for_match(candidate_title)
        if not norm_candidate:
            continue

        ratio = SequenceMatcher(None, norm_query, norm_candidate).ratio()
        tier = 0.0
        if candidate_title == clean_query:
            tier = 3.0
        elif norm_candidate == norm_query:
            tier = 2.0
        elif (truncated or len(norm_query) >= 10) and norm_candidate.startswith(
            norm_query
        ):
            tier = 1.5
        elif ratio >= 0.72:
            tier = 1.0
        else:
            continue

        try:
            play = int(item.get("play") or 0)
        except (TypeError, ValueError):
            play = 0
        score = (tier, ratio, play)
        if best_score is None or score > best_score:
            best_score = score
            best_bvid = bvid
    return best_bvid


def _subtitle_lang_priority(lan: str) -> int:
    """Prefer human Chinese subtitles, then Bilibili AI Chinese, then others."""
    normalized = str(lan or "").strip().lower()
    if normalized.startswith("zh"):
        return 0
    if normalized in {"ai-zh", "zh-ai"} or normalized.startswith("ai-zh"):
        return 1
    return 2


class BilibiliApiClient:
    def __init__(
        self,
        timeout_seconds: float = 15,
        sessdata: str = "",
        *,
        bili_jct: str = "",
        dedeuserid: str = "",
    ) -> None:
        self.timeout_seconds = max(float(timeout_seconds), 3.0)
        self._sessdata = self._normalize_sessdata(sessdata)
        self._bili_jct = self._normalize_cookie_token(bili_jct, "bili_jct")
        self._dedeuserid = self._normalize_cookie_token(dedeuserid, "DedeUserID")
        self._buvid3: str = ""
        self._buvid4: str = ""
        self._buvid_fetched_at: float = 0.0
        self._buvid_failed_at: float = 0.0
        self._buvid_lock = asyncio.Lock()
        self._wbi_mixin_key: str = ""
        self._wbi_fetched_at: float = 0.0
        self._wbi_lock = asyncio.Lock()
        self._resolve_cache: AsyncTTLCache[ResolvedVideo] = AsyncTTLCache(max_size=512)
        self._session: aiohttp.ClientSession | None = None

    def set_credentials(
        self,
        sessdata: str,
        *,
        bili_jct: str = "",
        dedeuserid: str = "",
    ) -> None:
        """Update Bilibili cookies at runtime after QR login or auto-refresh."""
        self._sessdata = self._normalize_sessdata(sessdata)
        self._bili_jct = self._normalize_cookie_token(bili_jct, "bili_jct")
        self._dedeuserid = self._normalize_cookie_token(dedeuserid, "DedeUserID")

    def _cookie_header(self) -> str:
        parts: list[str] = []
        if self._sessdata:
            parts.append(f"SESSDATA={self._sessdata}")
        if self._bili_jct:
            parts.append(f"bili_jct={self._bili_jct}")
        if self._dedeuserid:
            parts.append(f"DedeUserID={self._dedeuserid}")
        if self._buvid3:
            parts.append(f"buvid3={self._buvid3}")
        if self._buvid4:
            parts.append(f"buvid4={self._buvid4}")
        return "; ".join(parts)

    async def _ensure_buvid(self) -> None:
        """Lazily fetch and cache buvid3/buvid4 to avoid Bilibili -412 risk control."""
        now = time.monotonic()
        if self._buvid3 and now - self._buvid_fetched_at < 12 * 3600:
            return
        if not self._buvid3 and self._buvid_failed_at and now - self._buvid_failed_at < 60:
            return
        async with self._buvid_lock:
            now = time.monotonic()
            if self._buvid3 and now - self._buvid_fetched_at < 12 * 3600:
                return
            if not self._buvid3 and self._buvid_failed_at and now - self._buvid_failed_at < 60:
                return
            try:
                data = await self._get_json_url(f"{API_BASE}/x/frontend/finger/spi")
            except BilibiliApiError:
                self._buvid_failed_at = time.monotonic()
                return
            payload = data.get("data") if isinstance(data, dict) else None
            if isinstance(payload, dict):
                b3 = self._normalize_cookie_token(str(payload.get("b_3") or ""), "buvid3")
                b4 = self._normalize_cookie_token(str(payload.get("b_4") or ""), "buvid4")
                if b3:
                    self._buvid3 = b3
                    self._buvid4 = b4
                    self._buvid_fetched_at = time.monotonic()
                    self._buvid_failed_at = 0.0
                    return
            self._buvid_failed_at = time.monotonic()

    async def _get_wbi_mixin_key(self) -> str:
        """Fetch and cache the daily WBI mixin key from /x/web-interface/nav."""
        now = time.monotonic()
        if self._wbi_mixin_key and now - self._wbi_fetched_at < 6 * 3600:
            return self._wbi_mixin_key
        async with self._wbi_lock:
            now = time.monotonic()
            if self._wbi_mixin_key and now - self._wbi_fetched_at < 6 * 3600:
                return self._wbi_mixin_key
            try:
                data = await self._get_json_url(
                    f"{API_BASE}/x/web-interface/nav",
                    include_bilibili_cookie=True,
                )
            except BilibiliApiError:
                return ""
            nav_data = data.get("data") if isinstance(data, dict) else None
            wbi_img = nav_data.get("wbi_img") if isinstance(nav_data, dict) else None
            if not isinstance(wbi_img, dict):
                return ""
            mixin = mixin_key_from_urls(
                str(wbi_img.get("img_url") or ""),
                str(wbi_img.get("sub_url") or ""),
            )
            if mixin:
                self._wbi_mixin_key = mixin
                self._wbi_fetched_at = time.monotonic()
            return mixin

    async def get_session(self) -> aiohttp.ClientSession:
        return await self._get_session()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
                    ),
                    "Referer": "https://www.bilibili.com/",
                    "Accept": "application/json,text/plain,*/*",
                },
                trust_env=True,
            )
        return self._session

    async def close(self) -> None:
        await self._resolve_cache.cancel_all()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def resolve_reference(self, reference: VideoReference) -> ResolvedVideo:
        if reference.kind in _VIDEO_KINDS:
            return ResolvedVideo(reference.kind, reference.value)
        cache_key = f"{reference.kind}:{reference.value}"
        if reference.kind == "title_search":
            return await self._resolve_cache.get_or_fetch(
                cache_key,
                600,
                lambda: self.search_video_by_title(reference.value),
            )
        return await self._resolve_cache.get_or_fetch(
            cache_key,
            600,
            lambda: self._resolve_short_url(reference.value),
        )

    async def _resolve_short_url(self, url: str) -> ResolvedVideo:
        current = url
        for _ in range(6):
            self._validate_bilibili_url(current)
            direct = extract_video_reference(current)
            if direct and direct.kind in _VIDEO_KINDS:
                return ResolvedVideo(direct.kind, direct.value)
            if is_non_video_bilibili_url(current):
                raise NonVideoBilibiliError("该 B 站链接不是视频内容")

            session = await self._get_session()
            try:
                async with session.get(current, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if not location:
                            raise BilibiliApiError("B 站短链缺少跳转地址")
                        current = urljoin(current, location)
                        continue
                    if response.status >= 400:
                        raise BilibiliApiError(
                            f"B 站短链请求失败（HTTP {response.status}）"
                        )
                    body = (await response.content.read(200_000)).decode(
                        "utf-8", errors="ignore"
                    )
            except asyncio.TimeoutError as exc:
                raise BilibiliApiError("B 站短链解析超时") from exc
            except aiohttp.ClientError as exc:
                raise BilibiliApiError(f"B 站短链请求失败：{exc}") from exc

            embedded = _embedded_reference(body)
            if embedded is None:
                embedded = extract_video_reference(body)
            if embedded and embedded.kind in _VIDEO_KINDS:
                return ResolvedVideo(embedded.kind, embedded.value)
            break

        raise BilibiliApiError("没有从链接中找到有效的 B 站视频编号")

    async def search_video_by_title(self, title: str) -> ResolvedVideo:
        """Resolve a URL-less QQ mini-program Bilibili card by searching its title."""
        query = str(title or "").strip()
        if not query:
            raise BilibiliApiError("B 站小程序卡片标题为空")
        await self._ensure_buvid()

        candidates = [query]
        cleaned_query = _TRAILING_ELLIPSIS_RE.sub("", query).strip("“”‘’\"' ")
        if cleaned_query and cleaned_query != query:
            candidates.append(cleaned_query)

        last_error: BilibiliApiError | None = None
        for keyword in candidates:
            try:
                payload = await self._get_api_json(
                    "/x/web-interface/search/type",
                    {"search_type": "video", "keyword": keyword, "page": 1},
                )
            except BilibiliApiError as exc:
                last_error = exc
                continue
            items = payload.get("result")
            if not isinstance(items, list) or not items:
                continue
            bvid = _pick_best_video_search_match(query, items)
            if bvid:
                return ResolvedVideo("bvid", bvid)

        if last_error is not None:
            raise last_error
        raise BilibiliApiError(f"未能在 B 站找到与小程序卡片标题匹配的视频：{query}")

    async def fetch_video_info(self, resolved: ResolvedVideo) -> VideoInfo:
        params = {"bvid": resolved.value} if resolved.kind == "bvid" else {"aid": resolved.value}
        payload = await self._get_api_json("/x/web-interface/view", params)
        try:
            return video_from_view_data(payload)
        except ValueError as exc:
            raise BilibiliApiError(str(exc)) from exc

    async def fetch_up_name(self, uid: int) -> str:
        """Fetch an UP owner's nickname by numeric UID."""
        if uid <= 0:
            raise BilibiliApiError("UP 主 UID 无效")
        await self._ensure_buvid()
        payload = await self._get_api_json("/x/web-interface/card", {"mid": uid})
        card = payload.get("card") if isinstance(payload, dict) else None
        name = str(card.get("name") or "").strip() if isinstance(card, dict) else ""
        if not name:
            raise BilibiliApiError(f"未找到 UID 为 {uid} 的 UP 主信息")
        return name

    async def fetch_up_latest_videos(
        self, uid: int, *, limit: int = 5
    ) -> list[UpVideoBrief]:
        """Fetch an UP owner's latest uploaded videos sorted newest-first.

        Prefers WBI-signed /x/space/wbi/arc/search and falls back to
        /x/polymer/web-dynamic/v1/feed/space (DYNAMIC_TYPE_AV) on risk-control
        or signature failures.
        """
        if uid <= 0:
            raise BilibiliApiError("UP 主 UID 无效")
        await self._ensure_buvid()
        size = max(1, min(int(limit), 20))

        last_error: BilibiliApiError | None = None
        mixin_key = await self._get_wbi_mixin_key()
        if mixin_key:
            try:
                signed = sign_wbi_params(
                    {
                        "mid": uid,
                        "ps": size,
                        "pn": 1,
                        "order": "pubdate",
                    },
                    mixin_key,
                )
                payload = await self._get_api_json("/x/space/wbi/arc/search", signed)
                videos = self._parse_arc_search_videos(payload)
                return videos[:size]
            except BilibiliApiError as exc:
                last_error = exc

        try:
            payload = await self._get_api_json(
                "/x/polymer/web-dynamic/v1/feed/space",
                {"host_mid": uid, "features": "itemOpusStyle"},
            )
            videos = self._parse_dynamic_space_videos(payload)
            return videos[:size]
        except BilibiliApiError as exc:
            if last_error is not None:
                raise last_error
            raise exc

    @staticmethod
    def _parse_arc_search_videos(payload: dict[str, Any]) -> list[UpVideoBrief]:
        list_obj = payload.get("list") if isinstance(payload, dict) else None
        vlist = list_obj.get("vlist") if isinstance(list_obj, dict) else None
        if not isinstance(vlist, list):
            return []
        results: list[UpVideoBrief] = []
        for item in vlist:
            if not isinstance(item, dict):
                continue
            bvid = str(item.get("bvid") or "").strip()
            if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
                continue
            title = str(item.get("title") or "").strip()
            created = BilibiliApiClient._as_int(item.get("created"))
            results.append(UpVideoBrief(bvid=bvid, title=title, created=created))
        results.sort(key=lambda item: item.created, reverse=True)
        return results

    @staticmethod
    def _parse_dynamic_space_videos(payload: dict[str, Any]) -> list[UpVideoBrief]:
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return []
        results: list[UpVideoBrief] = []
        for item in items:
            if not isinstance(item, dict) or item.get("type") != "DYNAMIC_TYPE_AV":
                continue
            modules = item.get("modules")
            if not isinstance(modules, dict):
                continue
            dyn = modules.get("module_dynamic")
            major = dyn.get("major") if isinstance(dyn, dict) else None
            archive = major.get("archive") if isinstance(major, dict) else None
            if not isinstance(archive, dict):
                continue
            bvid = str(archive.get("bvid") or "").strip()
            if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
                continue
            title = str(archive.get("title") or "").strip()
            author = modules.get("module_author")
            created = (
                BilibiliApiClient._as_int(author.get("pub_ts"))
                if isinstance(author, dict)
                else 0
            )
            results.append(UpVideoBrief(bvid=bvid, title=title, created=created))
        results.sort(key=lambda item: item.created, reverse=True)
        return results

    async def fetch_public_subtitle(
        self,
        video: VideoInfo,
        *,
        max_chars: int = 12000,
        page_limit: int = 3,
    ) -> str:
        if not video.aid or not video.cid or max_chars <= 0:
            return ""

        pages: list[tuple[int, int, str]] = []
        seen_cids: set[int] = set()
        for page in video.pages:
            if page.cid and page.cid not in seen_cids:
                pages.append((page.index, page.cid, page.title))
                seen_cids.add(page.cid)
        if not pages:
            pages.append((1, video.cid, ""))
        if page_limit > 0:
            pages = pages[:page_limit]

        results = await asyncio.gather(
            *(
                self._fetch_public_subtitle_for_cid(video.aid, cid)
                for _, cid, _ in pages
            ),
            return_exceptions=True,
        )
        sections: list[str] = []
        for (index, _, title), result in zip(pages, results):
            if isinstance(result, Exception) or not result:
                continue
            heading = f"[P{index}{' ' + title if title else ''}]"
            sections.append(f"{heading}\n{result}")
        return self._fit_subtitle_text("\n\n".join(sections), max_chars)

    async def _fetch_public_subtitle_for_cid(self, aid: int, cid: int) -> str:
        player: dict[str, Any] | None = None
        # B 站已逐步将 AI 字幕接口迁移至 WBI 签名版 /x/player/wbi/v2，优先尝试并在失败时回退旧接口。
        mixin_key = await self._get_wbi_mixin_key()
        if mixin_key:
            try:
                signed = sign_wbi_params({"aid": aid, "cid": cid}, mixin_key)
                player = await self._get_api_json("/x/player/wbi/v2", signed)
            except BilibiliApiError:
                player = None
        if player is None:
            try:
                player = await self._get_api_json(
                    "/x/player/v2", {"aid": aid, "cid": cid}
                )
            except BilibiliApiError:
                return ""

        subtitle = player.get("subtitle") if isinstance(player, dict) else None
        entries = subtitle.get("subtitles") if isinstance(subtitle, dict) else None
        if not isinstance(entries, list) or not entries:
            return ""

        entries = sorted(
            (entry for entry in entries if isinstance(entry, dict)),
            key=lambda entry: _subtitle_lang_priority(str(entry.get("lan", ""))),
        )
        for entry in entries:
            subtitle_url = str(entry.get("subtitle_url") or "").strip()
            if not subtitle_url:
                continue
            if subtitle_url.startswith("//"):
                subtitle_url = "https:" + subtitle_url
            elif subtitle_url.lower().startswith("http://"):
                subtitle_url = "https://" + subtitle_url[7:]
            if not self._host_has_suffix(subtitle_url, _SUBTITLE_HOST_SUFFIXES):
                continue
            try:
                data = await self._get_json_url(subtitle_url)
            except BilibiliApiError:
                continue
            body = data.get("body") if isinstance(data, dict) else None
            if not isinstance(body, list):
                continue
            lines = [
                str(item.get("content") or "").strip()
                for item in body
                if isinstance(item, dict) and item.get("content")
            ]
            text = "\n".join(line for line in lines if line)
            if text:
                return text
        return ""

    @staticmethod
    def _fit_subtitle_text(text: str, max_chars: int) -> str:
        """Keep representative parts of a long transcript within the LLM budget."""
        if len(text) <= max_chars:
            return text
        if max_chars <= 80:
            return text[:max_chars]

        marker = "\n\n（中间字幕已省略）\n\n"
        available = max_chars - len(marker) * 2
        chunk_size = max(1, available // 3)
        middle_start = max((len(text) - chunk_size) // 2, chunk_size)
        end_start = max(len(text) - chunk_size, middle_start + chunk_size)
        return (
            text[:chunk_size]
            + marker
            + text[middle_start : middle_start + chunk_size]
            + marker
            + text[end_start:]
        )[:max_chars]

    async def fetch_featured_comments(
        self,
        video: VideoInfo,
        *,
        candidate_limit: int = 8,
        comment_limit: int = 2,
        reply_limit: int = 2,
    ) -> list[FeaturedComment]:
        """Randomly pick leading Bilibili hot comments with their replies."""
        if not video.aid or candidate_limit <= 0 or comment_limit <= 0:
            return []
        payload = await self._get_api_json(
            "/x/v2/reply",
            {
                "oid": video.aid,
                "type": 1,
                "pn": 1,
                "sort": 2,
            },
        )
        replies = payload.get("replies") if isinstance(payload, dict) else None
        if not isinstance(replies, list):
            return []

        candidates: list[FeaturedComment] = []
        for reply in replies:
            comment = self._comment_from_payload(reply, reply_limit=reply_limit)
            if comment:
                candidates.append(comment)
        if not candidates:
            return []
        pool_size = min(candidate_limit, len(candidates))
        pick_count = min(comment_limit, pool_size)
        picked_indices = sorted(random.sample(range(pool_size), k=pick_count))
        return [candidates[index] for index in picked_indices]

    async def fetch_image_data_uri(
        self,
        url: str,
        *,
        max_bytes: int = 8_000_000,
        max_dimension: int = 1280,
    ) -> str:
        """Download, decode and normalize an image before HTML rendering."""
        if not url:
            return ""
        session = await self._get_session()
        failures: list[str] = []
        request_timeout = aiohttp.ClientTimeout(
            total=min(self.timeout_seconds, 8),
            connect=min(self.timeout_seconds, 5),
            sock_read=min(self.timeout_seconds, 8),
        )
        for candidate_url in self._image_url_candidates(url):
            try:
                async with session.get(
                    candidate_url,
                    headers={
                        "Accept": (
                            "image/jpeg,image/png,image/webp,image/apng,"
                            "image/*;q=0.8,*/*;q=0.5"
                        )
                    },
                    timeout=request_timeout,
                ) as response:
                    if response.status >= 400:
                        failures.append(f"HTTP {response.status}")
                        continue
                    content_length = int(response.headers.get("Content-Length") or 0)
                    if content_length > max_bytes:
                        failures.append("图片文件过大")
                        continue
                    body = bytearray()
                    while len(body) <= max_bytes:
                        chunk = await response.content.read(
                            min(64 * 1024, max_bytes + 1 - len(body))
                        )
                        if not chunk:
                            break
                        body.extend(chunk)
                    content = bytes(body)
                    if len(content) > max_bytes:
                        failures.append("图片文件过大")
                        continue
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                failures.append(type(exc).__name__)
                continue

            try:
                normalized_bytes = await asyncio.to_thread(
                    self._normalize_image_bytes, content, max_dimension
                )
            except Exception as exc:
                failures.append(f"解码失败：{type(exc).__name__}")
                continue
            encoded = base64.b64encode(normalized_bytes).decode("ascii")
            return f"data:image/jpeg;base64,{encoded}"

        logger.warning(
            "B站图片下载失败，已尝试备用图床：%s（%s）",
            url,
            "、".join(failures[-4:]) or "无可用图片地址",
        )
        return ""

    async def _get_api_json(
        self,
        path: str,
        params: dict[str, Any],
        *,
        base: str = API_BASE,
    ) -> dict[str, Any]:
        if base == API_BASE and not self._buvid3:
            await self._ensure_buvid()
        data = await self._get_json_url(
            base + path, params=params, include_bilibili_cookie=True
        )
        if not isinstance(data, dict):
            raise BilibiliApiError("B 站接口返回了无效数据")
        code = data.get("code")
        if code != 0:
            message = str(data.get("message") or data.get("msg") or "未知错误")
            raise BilibiliApiError(f"B 站接口错误 {code}：{message}")
        payload = data.get("data")
        if not isinstance(payload, dict):
            raise BilibiliApiError("B 站接口缺少 data 字段")
        return payload

    async def _get_json_url(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        include_bilibili_cookie: bool = False,
    ) -> dict[str, Any]:
        session = await self._get_session()
        headers: dict[str, str] | None = None
        if include_bilibili_cookie:
            cookie_header = self._cookie_header()
            if cookie_header:
                headers = {"Cookie": cookie_header}
        try:
            async with session.get(url, params=params, headers=headers) as response:
                if response.status >= 400:
                    raise BilibiliApiError(f"HTTP 请求失败（{response.status}）")
                raw = await response.text(encoding="utf-8", errors="ignore")
        except asyncio.TimeoutError as exc:
            raise BilibiliApiError("请求 B 站接口超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliApiError(f"请求 B 站接口失败：{exc}") from exc
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BilibiliApiError("B 站接口没有返回 JSON") from exc
        if not isinstance(decoded, dict):
            raise BilibiliApiError("B 站接口返回的 JSON 格式无效")
        return decoded

    @staticmethod
    def _validate_bilibili_url(url: str) -> None:
        try:
            parsed = urlparse(url)
            port = parsed.port
        except ValueError as exc:
            raise BilibiliApiError("B 站链接端口无效") from exc
        host = (parsed.hostname or "").lower()
        allowed = host in _SHORT_HOSTS or host in _PAGE_HOSTS or host.endswith(".bilibili.com")
        if (
            parsed.scheme != "https"
            or port not in (None, 443)
            or parsed.username
            or parsed.password
            or not allowed
        ):
            raise BilibiliApiError("拒绝访问非 B 站链接")

    @staticmethod
    def _normalize_image_bytes(content: bytes, max_dimension: int) -> bytes:
        with Image.open(BytesIO(content)) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            if image.mode in {"RGBA", "LA"}:
                background = Image.new("RGB", image.size, "white")
                background.paste(image, mask=image.getchannel("A"))
                image = background
            elif image.mode != "RGB":
                image = image.convert("RGB")
            normalized = BytesIO()
            image.save(normalized, format="JPEG", quality=90)
            return normalized.getvalue()

    @staticmethod
    def _normalize_sessdata(value: str) -> str:
        """Accept a SESSDATA value without ever forwarding it to non-Bili hosts."""
        return clean_cookie_value(value, "SESSDATA")

    @staticmethod
    def _normalize_cookie_token(value: str, name: str) -> str:
        return clean_cookie_value(value, name)

    @staticmethod
    def _host_has_suffix(url: str, suffixes: tuple[str, ...]) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and any(
            host == suffix[1:] or host.endswith(suffix) for suffix in suffixes
        )

    @staticmethod
    def _image_url_candidates(url: str) -> list[str]:
        """Return fast Bilibili image-CDN alternatives for one trusted image URL."""
        if url.startswith("//"):
            url = "https:" + url
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not any(
            host == suffix[1:] or host.endswith(suffix)
            for suffix in _IMAGE_HOST_SUFFIXES
        ):
            return []

        candidates: list[str] = [
            urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, ""))
        ]
        if host.endswith(".hdslb.com"):
            for cdn_host in ("i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com", "i3.hdslb.com"):
                candidates.append(
                    urlunsplit(("https", cdn_host, parsed.path, parsed.query, ""))
                )
        return list(dict.fromkeys(candidates))

    @staticmethod
    def _as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _extract_comment_fields(
        cls, payload: Any
    ) -> tuple[str, str, str, int, str] | None:
        if not isinstance(payload, dict):
            return None
        content = payload.get("content")
        message = (
            str(content.get("message") or "").strip()
            if isinstance(content, dict)
            else ""
        )
        if not message:
            return None
        member = payload.get("member")
        author_name = (
            str(member.get("uname") or "").strip()
            if isinstance(member, dict)
            else ""
        ) or "B站用户"
        author_face_url = (
            str(member.get("avatar") or "").strip()
            if isinstance(member, dict)
            else ""
        )
        reply_control = payload.get("reply_control")
        location = (
            str(reply_control.get("location") or "").strip()
            if isinstance(reply_control, dict)
            else ""
        )
        return (
            author_name,
            author_face_url,
            message,
            cls._as_int(payload.get("like")),
            location,
        )

    @classmethod
    def _comment_from_payload(
        cls,
        payload: Any,
        *,
        reply_limit: int,
    ) -> FeaturedComment | None:
        fields = cls._extract_comment_fields(payload)
        if fields is None:
            return None
        author_name, author_face_url, message, like_count, location = fields
        replies = payload.get("replies")
        parsed_replies: list[CommentReply] = []
        if isinstance(replies, list) and reply_limit > 0:
            seen_reply_ids: set[str] = set()
            for reply in replies:
                if isinstance(reply, dict):
                    reply_id = str(reply.get("rpid") or "")
                    if reply_id and reply_id in seen_reply_ids:
                        continue
                    if reply_id:
                        seen_reply_ids.add(reply_id)
                parsed = cls._reply_from_payload(reply)
                if parsed:
                    parsed_replies.append(parsed)
                if len(parsed_replies) >= reply_limit:
                    break
        return FeaturedComment(
            author_name=author_name,
            author_face_url=author_face_url,
            content=message,
            like_count=like_count,
            replies=parsed_replies,
            location=location,
        )

    @classmethod
    def _reply_from_payload(cls, payload: Any) -> CommentReply | None:
        fields = cls._extract_comment_fields(payload)
        if fields is None:
            return None
        author_name, author_face_url, message, like_count, location = fields
        return CommentReply(
            author_name=author_name,
            author_face_url=author_face_url,
            content=message,
            like_count=like_count,
            location=location,
        )
