"""Bilibili Web QR login and official Cookie auto-refresh support.

Kept free of AstrBot imports so the entire authentication and refresh flow can
be unit tested directly.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp
import qrcode

PASSPORT_BASE = "https://passport.bilibili.com"
WEB_BASE = "https://www.bilibili.com"
API_BASE = "https://api.bilibili.com"

# B 站官方 Web Cookie 刷新接口使用的 RSA-1024 公钥（用于生成 correspondPath）。
BILIBILI_CORRESPOND_PUBLIC_KEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg\n"
    "Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71\n"
    "nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40\n"
    "JNrRuoEUXpabUzGB8QIDAQAB\n"
    "-----END PUBLIC KEY-----"
)

_REFRESH_CSRF_RE = re.compile(
    r'<div\s+id=["\']1-name["\'][^>]*>\s*([^<\s]+)\s*</div>', re.IGNORECASE
)


class BilibiliAuthError(RuntimeError):
    """Raised when Bilibili authentication or Cookie refresh fails."""


class BilibiliAuthExpiredError(BilibiliAuthError):
    """Raised when the current Bilibili Cookie has already expired (-101)."""


def clean_cookie_value(value: str, key_name: str = "") -> str:
    """Normalize a Bilibili cookie token and strip any CRLF injection characters."""
    text = str(value or "").strip()
    if key_name:
        prefix = f"{key_name}="
        if text.startswith(prefix):
            text = text[len(prefix) :].split(";", 1)[0].strip()
    if "\r" in text or "\n" in text:
        return ""
    return text


_clean_cookie_value = clean_cookie_value


@dataclass(frozen=True, slots=True)
class BilibiliCredentials:
    sessdata: str = ""
    bili_jct: str = ""
    dedeuserid: str = ""
    refresh_token: str = ""
    updated_at: float = 0.0
    source: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "sessdata", _clean_cookie_value(self.sessdata, "SESSDATA")
        )
        object.__setattr__(
            self, "bili_jct", _clean_cookie_value(self.bili_jct, "bili_jct")
        )
        object.__setattr__(
            self, "dedeuserid", _clean_cookie_value(self.dedeuserid, "DedeUserID")
        )
        object.__setattr__(
            self, "refresh_token", _clean_cookie_value(self.refresh_token)
        )
        object.__setattr__(self, "source", str(self.source or "").strip())

    @property
    def is_logged_in(self) -> bool:
        return bool(self.sessdata)

    @property
    def can_refresh(self) -> bool:
        return bool(self.sessdata and self.bili_jct and self.refresh_token)

    def cookie_header(self) -> str:
        parts: list[str] = []
        if self.sessdata:
            parts.append(f"SESSDATA={self.sessdata}")
        if self.bili_jct:
            parts.append(f"bili_jct={self.bili_jct}")
        if self.dedeuserid:
            parts.append(f"DedeUserID={self.dedeuserid}")
        return "; ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessdata": self.sessdata,
            "bili_jct": self.bili_jct,
            "dedeuserid": self.dedeuserid,
            "refresh_token": self.refresh_token,
            "updated_at": float(self.updated_at or 0.0),
            "source": self.source,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BilibiliCredentials:
        if not isinstance(data, dict):
            return cls()
        try:
            updated_at = float(data.get("updated_at") or 0.0)
        except (TypeError, ValueError):
            updated_at = 0.0
        return cls(
            sessdata=str(data.get("sessdata") or ""),
            bili_jct=str(data.get("bili_jct") or ""),
            dedeuserid=str(data.get("dedeuserid") or ""),
            refresh_token=str(data.get("refresh_token") or ""),
            updated_at=updated_at,
            source=str(data.get("source") or ""),
        )

    @classmethod
    def from_json(cls, raw: str | None) -> BilibiliCredentials:
        if not raw:
            return cls()
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            return cls()
        return cls.from_dict(decoded)


class BilibiliAuthStore:
    """Persist Bilibili credentials to a JSON file in the plugin data directory."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> BilibiliCredentials:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return BilibiliCredentials()
        return BilibiliCredentials.from_json(raw)

    def save(self, credentials: BilibiliCredentials) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(credentials.to_json(), encoding="utf-8")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, self.path)

    def clear(self) -> bool:
        try:
            self.path.unlink()
            return True
        except FileNotFoundError:
            return False


@dataclass(frozen=True, slots=True)
class QRCodeSession:
    url: str
    qrcode_key: str


@dataclass(frozen=True, slots=True)
class QRCodePollResult:
    # waiting | scanned | expired | success
    status: str
    message: str
    credentials: BilibiliCredentials | None = None


@dataclass(frozen=True, slots=True)
class CookieInfoResult:
    need_refresh: bool
    timestamp_ms: int


@dataclass(frozen=True, slots=True)
class NavUserInfo:
    is_login: bool
    uname: str = ""
    mid: int = 0
    vip_label: str = ""


def generate_correspond_path(timestamp_ms: int) -> str:
    """Encrypt ``refresh_{timestamp_ms}`` with Bilibili's RSA-OAEP (SHA-256) key."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:
        raise BilibiliAuthError(
            "缺少 cryptography 依赖，无法生成 Cookie 刷新所需的 correspondPath"
        ) from exc

    public_key = serialization.load_pem_public_key(
        BILIBILI_CORRESPOND_PUBLIC_KEY_PEM.encode("ascii")
    )
    plaintext = f"refresh_{int(timestamp_ms)}".encode()
    ciphertext = public_key.encrypt(
        plaintext,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return ciphertext.hex()


def render_qrcode_png(url: str) -> bytes:
    """Render a QR code PNG image for the given login URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _extract_cookies_from_response(
    response: aiohttp.ClientResponse,
    fallback_url: str = "",
) -> dict[str, str]:
    extracted: dict[str, str] = {}
    cookies = getattr(response, "cookies", None)
    if cookies:
        for key in ("SESSDATA", "bili_jct", "DedeUserID"):
            morsel = cookies.get(key)
            if morsel is not None and getattr(morsel, "value", ""):
                extracted[key] = str(morsel.value)

    # 兼容直接从 Set-Cookie 头提取（某些测试替身或代理下 response.cookies 为空）。
    headers = getattr(response, "headers", None)
    if headers is not None and hasattr(headers, "getall"):
        for raw_cookie in headers.getall("Set-Cookie", []):
            first_pair = str(raw_cookie).split(";", 1)[0]
            if "=" not in first_pair:
                continue
            name, value = first_pair.split("=", 1)
            name = name.strip()
            if name in ("SESSDATA", "bili_jct", "DedeUserID") and name not in extracted:
                extracted[name] = value.strip()

    # 扫码登录成功时 B 站也会在 data.url 的查询参数里携带凭证。
    if fallback_url:
        query = parse_qs(urlparse(fallback_url).query)
        for key in ("SESSDATA", "bili_jct", "DedeUserID"):
            if key not in extracted and query.get(key):
                extracted[key] = str(query[key][0])

    return extracted


class BilibiliAuthClient:
    """Async client for Bilibili Web QR login and Cookie refresh endpoints."""

    def __init__(self, session_getter) -> None:
        self._get_session = session_getter

    async def generate_qrcode(self) -> QRCodeSession:
        payload = await self._request_json(
            "GET",
            f"{PASSPORT_BASE}/x/passport-login/web/qrcode/generate",
        )
        code = payload.get("code")
        if code != 0:
            raise BilibiliAuthError(
                f"生成登录二维码失败（code={code}）：{payload.get('message') or '未知错误'}"
            )
        data = payload.get("data") or {}
        url = str(data.get("url") or "").strip()
        qrcode_key = str(data.get("qrcode_key") or "").strip()
        if not url or not qrcode_key:
            raise BilibiliAuthError("B 站未返回有效的二维码数据")
        return QRCodeSession(url=url, qrcode_key=qrcode_key)

    async def poll_qrcode(self, qrcode_key: str) -> QRCodePollResult:
        session = await self._get_session()
        url = f"{PASSPORT_BASE}/x/passport-login/web/qrcode/poll"
        try:
            async with session.get(url, params={"qrcode_key": qrcode_key}) as response:
                if response.status >= 400:
                    raise BilibiliAuthError(f"轮询二维码状态失败（HTTP {response.status}）")
                raw = await response.text(encoding="utf-8", errors="ignore")
                decoded = self._parse_json(raw)
                if decoded.get("code") != 0:
                    raise BilibiliAuthError(
                        f"轮询二维码状态异常：{decoded.get('message') or '未知错误'}"
                    )
                data = decoded.get("data") or {}
                poll_code = int(data.get("code", -1))
                poll_msg = str(data.get("message") or "")
                if poll_code == 86101:
                    return QRCodePollResult("waiting", poll_msg or "等待扫码")
                if poll_code == 86090:
                    return QRCodePollResult("scanned", poll_msg or "已扫码，请在手机端确认")
                if poll_code == 86038:
                    return QRCodePollResult("expired", poll_msg or "二维码已失效")
                if poll_code != 0:
                    raise BilibiliAuthError(
                        f"扫码登录失败（code={poll_code}）：{poll_msg or '未知错误'}"
                    )
                cookies = _extract_cookies_from_response(
                    response, fallback_url=str(data.get("url") or "")
                )
                refresh_token = str(data.get("refresh_token") or "").strip()
                credentials = BilibiliCredentials(
                    sessdata=cookies.get("SESSDATA", ""),
                    bili_jct=cookies.get("bili_jct", ""),
                    dedeuserid=cookies.get("DedeUserID", ""),
                    refresh_token=refresh_token,
                    updated_at=time.time(),
                    source="qrcode",
                )
                if not credentials.is_logged_in:
                    raise BilibiliAuthError("扫码已确认，但未获取到 SESSDATA")
                return QRCodePollResult("success", "登录成功", credentials)
        except asyncio.TimeoutError as exc:
            raise BilibiliAuthError("轮询二维码状态超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliAuthError(f"轮询二维码状态网络错误：{exc}") from exc

    async def check_cookie_refresh(
        self, credentials: BilibiliCredentials
    ) -> CookieInfoResult:
        if not credentials.is_logged_in:
            raise BilibiliAuthExpiredError("当前未登录")
        params = {"csrf": credentials.bili_jct} if credentials.bili_jct else None
        payload = await self._request_json(
            "GET",
            f"{PASSPORT_BASE}/x/passport-login/web/cookie/info",
            params=params,
            headers={"Cookie": credentials.cookie_header()},
        )
        code = payload.get("code")
        if code == -101:
            raise BilibiliAuthExpiredError("B 站登录态已过期，请重新扫码登录")
        if code != 0:
            raise BilibiliAuthError(
                f"检查 Cookie 状态失败（code={code}）：{payload.get('message') or '未知错误'}"
            )
        data = payload.get("data") or {}
        need_refresh = bool(data.get("refresh", False))
        try:
            timestamp_ms = int(data.get("timestamp") or int(time.time() * 1000))
        except (TypeError, ValueError):
            timestamp_ms = int(time.time() * 1000)
        return CookieInfoResult(need_refresh=need_refresh, timestamp_ms=timestamp_ms)

    async def fetch_refresh_csrf(
        self, credentials: BilibiliCredentials, correspond_path: str
    ) -> str:
        session = await self._get_session()
        url = f"{WEB_BASE}/correspond/1/{correspond_path}"
        headers = {"Cookie": credentials.cookie_header()}
        try:
            async with session.get(url, headers=headers) as response:
                if response.status >= 400:
                    raise BilibiliAuthError(
                        f"获取 refresh_csrf 失败（HTTP {response.status}）"
                    )
                html = await response.text(encoding="utf-8", errors="ignore")
        except asyncio.TimeoutError as exc:
            raise BilibiliAuthError("获取 refresh_csrf 超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliAuthError(f"获取 refresh_csrf 失败：{exc}") from exc

        match = _REFRESH_CSRF_RE.search(html)
        if not match:
            raise BilibiliAuthError("未能从 correspond 页面解析出 refresh_csrf")
        return match.group(1).strip()

    async def refresh_cookie(
        self, credentials: BilibiliCredentials, refresh_csrf: str
    ) -> tuple[BilibiliCredentials, str]:
        if not credentials.can_refresh:
            raise BilibiliAuthError("缺少 bili_jct 或 refresh_token，无法刷新 Cookie")
        session = await self._get_session()
        url = f"{PASSPORT_BASE}/x/passport-login/web/cookie/refresh"
        form_data = {
            "csrf": credentials.bili_jct,
            "refresh_csrf": refresh_csrf,
            "source": "main_web",
            "refresh_token": credentials.refresh_token,
        }
        headers = {"Cookie": credentials.cookie_header()}
        try:
            async with session.post(url, data=form_data, headers=headers) as response:
                if response.status >= 400:
                    raise BilibiliAuthError(f"刷新 Cookie 失败（HTTP {response.status}）")
                raw = await response.text(encoding="utf-8", errors="ignore")
                decoded = self._parse_json(raw)
                code = decoded.get("code")
                if code == -101:
                    raise BilibiliAuthExpiredError("B 站登录态已过期，无法刷新")
                if code != 0:
                    raise BilibiliAuthError(
                        f"刷新 Cookie 失败（code={code}）：{decoded.get('message') or '未知错误'}"
                    )
                data = decoded.get("data") or {}
                cookies = _extract_cookies_from_response(response)
                new_refresh_token = str(data.get("refresh_token") or "").strip()
                new_credentials = BilibiliCredentials(
                    sessdata=cookies.get("SESSDATA") or credentials.sessdata,
                    bili_jct=cookies.get("bili_jct") or credentials.bili_jct,
                    dedeuserid=cookies.get("DedeUserID") or credentials.dedeuserid,
                    refresh_token=new_refresh_token or credentials.refresh_token,
                    updated_at=time.time(),
                    source="refreshed",
                )
                if not cookies.get("SESSDATA") or not new_refresh_token:
                    raise BilibiliAuthError("刷新接口返回成功，但未下发新的 Cookie 或 refresh_token")
                return new_credentials, credentials.refresh_token
        except asyncio.TimeoutError as exc:
            raise BilibiliAuthError("刷新 Cookie 超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliAuthError(f"刷新 Cookie 网络错误：{exc}") from exc

    async def confirm_refresh(
        self, new_credentials: BilibiliCredentials, old_refresh_token: str
    ) -> None:
        payload = await self._request_json(
            "POST",
            f"{PASSPORT_BASE}/x/passport-login/web/confirm/refresh",
            data={
                "csrf": new_credentials.bili_jct,
                "refresh_token": old_refresh_token,
            },
            headers={"Cookie": new_credentials.cookie_header()},
        )
        code = payload.get("code")
        if code != 0:
            raise BilibiliAuthError(
                f"确认 Cookie 刷新失败（code={code}）：{payload.get('message') or '未知错误'}"
            )

    async def check_and_refresh(
        self,
        credentials: BilibiliCredentials,
        *,
        force: bool = False,
    ) -> tuple[bool, BilibiliCredentials]:
        """Check whether Cookie needs refresh; if so, complete the official flow."""
        if not credentials.can_refresh:
            raise BilibiliAuthError(
                "当前凭证缺少 bili_jct 或 refresh_token，仅支持通过扫码登录获得的凭证自动刷新"
            )
        info = await self.check_cookie_refresh(credentials)
        if not info.need_refresh and not force:
            return False, credentials
        correspond_path = generate_correspond_path(info.timestamp_ms)
        refresh_csrf = await self.fetch_refresh_csrf(credentials, correspond_path)
        new_credentials, old_refresh_token = await self.refresh_cookie(
            credentials, refresh_csrf
        )
        await self.confirm_refresh(new_credentials, old_refresh_token)
        return True, new_credentials

    async def fetch_nav_user(self, credentials: BilibiliCredentials) -> NavUserInfo:
        if not credentials.is_logged_in:
            return NavUserInfo(is_login=False)
        payload = await self._request_json(
            "GET",
            f"{API_BASE}/x/web-interface/nav",
            headers={"Cookie": credentials.cookie_header()},
        )
        code = payload.get("code")
        if code == -101:
            return NavUserInfo(is_login=False)
        if code != 0:
            raise BilibiliAuthError(
                f"查询登录状态失败（code={code}）：{payload.get('message') or '未知错误'}"
            )
        data = payload.get("data") or {}
        if not data.get("isLogin"):
            return NavUserInfo(is_login=False)
        vip = data.get("vip") or {}
        vip_label = str(((vip.get("label") or {}).get("text")) or "").strip()
        try:
            mid = int(data.get("mid") or 0)
        except (TypeError, ValueError):
            mid = 0
        return NavUserInfo(
            is_login=True,
            uname=str(data.get("uname") or "").strip(),
            mid=mid,
            vip_label=vip_label,
        )

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        session = await self._get_session()
        request_fn = session.post if method.upper() == "POST" else session.get
        kwargs: dict[str, Any] = {}
        if params is not None:
            kwargs["params"] = params
        if data is not None:
            kwargs["data"] = data
        if headers is not None:
            kwargs["headers"] = headers
        try:
            async with request_fn(url, **kwargs) as response:
                if response.status >= 400:
                    raise BilibiliAuthError(f"请求 B 站登录接口失败（HTTP {response.status}）")
                raw = await response.text(encoding="utf-8", errors="ignore")
        except asyncio.TimeoutError as exc:
            raise BilibiliAuthError("请求 B 站登录接口超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliAuthError(f"请求 B 站登录接口失败：{exc}") from exc
        return self._parse_json(raw)

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BilibiliAuthError("B 站登录接口未返回有效 JSON") from exc
        if not isinstance(decoded, dict):
            raise BilibiliAuthError("B 站登录接口返回的 JSON 格式无效")
        return decoded
