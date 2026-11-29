import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from bilibili_parser.auth import (
    BilibiliAuthClient,
    BilibiliAuthError,
    BilibiliAuthExpiredError,
    BilibiliAuthStore,
    BilibiliCredentials,
    generate_correspond_path,
    render_qrcode_png,
)


class _FakeHeaders:
    def __init__(self, set_cookies: list[str] | None = None) -> None:
        self._set_cookies = list(set_cookies or [])

    def getall(self, key: str, default: Any = None) -> list[str]:
        if key.lower() == "set-cookie":
            return list(self._set_cookies)
        return list(default or [])


class _FakeResponse:
    def __init__(
        self,
        body: str | dict[str, Any],
        *,
        status: int = 200,
        set_cookies: list[str] | None = None,
    ) -> None:
        self.status = status
        self._body = body if isinstance(body, str) else json.dumps(body)
        self.headers = _FakeHeaders(set_cookies)
        self.cookies: dict[str, Any] = {}

    async def text(self, encoding: str = "utf-8", errors: str = "ignore") -> str:
        return self._body

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeSession:
    def __init__(self, routes: list[tuple[str, str, _FakeResponse]]) -> None:
        self._routes = list(routes)
        self.calls: list[dict[str, Any]] = []

    def _dispatch(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        for idx, (route_method, needle, response) in enumerate(self._routes):
            if route_method == method and needle in url:
                self._routes.pop(idx)
                return response
        raise AssertionError(f"Unexpected {method} {url}")

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self._dispatch("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self._dispatch("POST", url, **kwargs)


class BilibiliCredentialsTests(unittest.TestCase):
    def test_normalization_and_cookie_header(self):
        creds = BilibiliCredentials(
            sessdata="SESSDATA=abc123; Path=/",
            bili_jct="bili_jct=csrf456; Domain=.bilibili.com",
            dedeuserid="DedeUserID=10086",
            refresh_token="ref_tok_789",
            updated_at=1700000000.0,
            source="qrcode",
        )
        self.assertTrue(creds.is_logged_in)
        self.assertTrue(creds.can_refresh)
        self.assertEqual(creds.sessdata, "abc123")
        self.assertEqual(creds.bili_jct, "csrf456")
        self.assertEqual(creds.dedeuserid, "10086")
        self.assertEqual(
            creds.cookie_header(),
            "SESSDATA=abc123; bili_jct=csrf456; DedeUserID=10086",
        )

    def test_rejects_crlf_injection(self):
        creds = BilibiliCredentials(sessdata="abc\r\nX-Evil: 1")
        self.assertFalse(creds.is_logged_in)
        self.assertEqual(creds.cookie_header(), "")

    def test_store_round_trip_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BilibiliAuthStore(Path(tmp) / "bilibili_auth.json")
            self.assertFalse(store.load().is_logged_in)

            creds = BilibiliCredentials(
                sessdata="s1",
                bili_jct="j1",
                dedeuserid="42",
                refresh_token="rt1",
                updated_at=1234.5,
                source="qrcode",
            )
            store.save(creds)
            loaded = store.load()
            self.assertEqual(loaded, creds)

            self.assertTrue(store.clear())
            self.assertFalse(store.clear())
            self.assertFalse(store.load().is_logged_in)

    def test_generate_correspond_path_and_render_qrcode(self):
        path_a = generate_correspond_path(1700000000000)
        path_b = generate_correspond_path(1700000000000)
        self.assertEqual(len(path_a), 256)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in path_a))
        # OAEP uses random padding so two encryptions of the same timestamp differ.
        self.assertNotEqual(path_a, path_b)

        png = render_qrcode_png("https://passport.bilibili.com/h5-app/passport/login/scan?navhide=1")
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))


class BilibiliAuthClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_qr_login_lifecycle(self):
        session = _FakeSession(
            [
                (
                    "GET",
                    "/qrcode/generate",
                    _FakeResponse(
                        {
                            "code": 0,
                            "data": {
                                "url": "https://passport.bilibili.com/scan?key=k1",
                                "qrcode_key": "k1",
                            },
                        }
                    ),
                ),
                (
                    "GET",
                    "/qrcode/poll",
                    _FakeResponse({"code": 0, "data": {"code": 86101, "message": "未扫码"}}),
                ),
                (
                    "GET",
                    "/qrcode/poll",
                    _FakeResponse({"code": 0, "data": {"code": 86090, "message": "已扫码"}}),
                ),
                (
                    "GET",
                    "/qrcode/poll",
                    _FakeResponse(
                        {
                            "code": 0,
                            "data": {
                                "code": 0,
                                "refresh_token": "rt_new",
                                "url": "https://passport.biligame.com/x?DedeUserID=999&SESSDATA=s_url&bili_jct=j_url",
                            },
                        },
                        set_cookies=["SESSDATA=s_cookie; Path=/", "bili_jct=j_cookie; Path=/"],
                    ),
                ),
            ]
        )

        async def get_session():
            return session

        client = BilibiliAuthClient(get_session)
        qr = await client.generate_qrcode()
        self.assertEqual(qr.qrcode_key, "k1")

        r1 = await client.poll_qrcode("k1")
        self.assertEqual(r1.status, "waiting")

        r2 = await client.poll_qrcode("k1")
        self.assertEqual(r2.status, "scanned")

        r3 = await client.poll_qrcode("k1")
        self.assertEqual(r3.status, "success")
        assert r3.credentials is not None
        # Cookie header takes precedence; DedeUserID falls back to callback URL.
        self.assertEqual(r3.credentials.sessdata, "s_cookie")
        self.assertEqual(r3.credentials.bili_jct, "j_cookie")
        self.assertEqual(r3.credentials.dedeuserid, "999")
        self.assertEqual(r3.credentials.refresh_token, "rt_new")
        self.assertTrue(r3.credentials.can_refresh)

    async def test_check_and_refresh_full_flow(self):
        old_creds = BilibiliCredentials(
            sessdata="old_sess",
            bili_jct="old_jct",
            dedeuserid="1001",
            refresh_token="old_rt",
            source="qrcode",
        )
        session = _FakeSession(
            [
                (
                    "GET",
                    "/web/cookie/info",
                    _FakeResponse(
                        {
                            "code": 0,
                            "data": {"refresh": True, "timestamp": 1700000123456},
                        }
                    ),
                ),
                (
                    "GET",
                    "/correspond/1/",
                    _FakeResponse(
                        '<html><body><div id="1-name">csrf_from_html</div></body></html>'
                    ),
                ),
                (
                    "POST",
                    "/web/cookie/refresh",
                    _FakeResponse(
                        {
                            "code": 0,
                            "data": {"status": 0, "refresh_token": "new_rt"},
                        },
                        set_cookies=[
                            "SESSDATA=new_sess; Path=/",
                            "bili_jct=new_jct; Path=/",
                            "DedeUserID=1001; Path=/",
                        ],
                    ),
                ),
                (
                    "POST",
                    "/web/confirm/refresh",
                    _FakeResponse({"code": 0, "message": "0"}),
                ),
            ]
        )

        async def get_session():
            return session

        client = BilibiliAuthClient(get_session)
        refreshed, new_creds = await client.check_and_refresh(old_creds)
        self.assertTrue(refreshed)
        self.assertEqual(new_creds.sessdata, "new_sess")
        self.assertEqual(new_creds.bili_jct, "new_jct")
        self.assertEqual(new_creds.refresh_token, "new_rt")
        self.assertEqual(new_creds.source, "refreshed")

        # Confirm refresh must use the NEW cookie & NEW csrf with the OLD refresh_token.
        confirm_call = session.calls[-1]
        self.assertIn("/web/confirm/refresh", confirm_call["url"])
        self.assertEqual(confirm_call["data"]["csrf"], "new_jct")
        self.assertEqual(confirm_call["data"]["refresh_token"], "old_rt")
        self.assertIn("SESSDATA=new_sess", confirm_call["headers"]["Cookie"])

    async def test_check_and_refresh_not_needed(self):
        creds = BilibiliCredentials(
            sessdata="s1", bili_jct="j1", refresh_token="rt1", source="qrcode"
        )
        session = _FakeSession(
            [
                (
                    "GET",
                    "/web/cookie/info",
                    _FakeResponse({"code": 0, "data": {"refresh": False, "timestamp": 1}}),
                )
            ]
        )

        async def get_session():
            return session

        client = BilibiliAuthClient(get_session)
        refreshed, returned = await client.check_and_refresh(creds)
        self.assertFalse(refreshed)
        self.assertEqual(returned, creds)

    async def test_check_cookie_expired_raises_specific_error(self):
        creds = BilibiliCredentials(
            sessdata="s1", bili_jct="j1", refresh_token="rt1", source="qrcode"
        )
        session = _FakeSession(
            [
                (
                    "GET",
                    "/web/cookie/info",
                    _FakeResponse({"code": -101, "message": "账号未登录"}),
                )
            ]
        )

        async def get_session():
            return session

        client = BilibiliAuthClient(get_session)
        with self.assertRaises(BilibiliAuthExpiredError):
            await client.check_and_refresh(creds)

    async def test_manual_creds_cannot_refresh(self):
        creds = BilibiliCredentials(sessdata="only_sess", source="manual")

        async def get_session():
            raise AssertionError("should not be called")

        client = BilibiliAuthClient(get_session)
        with self.assertRaises(BilibiliAuthError):
            await client.check_and_refresh(creds)

    async def test_fetch_nav_user(self):
        creds = BilibiliCredentials(sessdata="s1", bili_jct="j1")
        session = _FakeSession(
            [
                (
                    "GET",
                    "/x/web-interface/nav",
                    _FakeResponse(
                        {
                            "code": 0,
                            "data": {
                                "isLogin": True,
                                "uname": "测试UP",
                                "mid": 123456,
                                "vip": {"label": {"text": "年度大会员"}},
                            },
                        }
                    ),
                )
            ]
        )

        async def get_session():
            return session

        client = BilibiliAuthClient(get_session)
        nav = await client.fetch_nav_user(creds)
        self.assertTrue(nav.is_login)
        self.assertEqual(nav.uname, "测试UP")
        self.assertEqual(nav.mid, 123456)
        self.assertEqual(nav.vip_label, "年度大会员")


if __name__ == "__main__":
    unittest.main()
