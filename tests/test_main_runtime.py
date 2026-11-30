"""Runtime tests for the streamlined Bilibili video summary plugin."""

import asyncio
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jinja2 import Template

from astrbot_stub import load_plugin_main

PLUGIN = load_plugin_main()
MODELS = __import__(
    "astrbot_plugin_bilibili_media_parser.bilibili_parser.models",
    fromlist=["models"],
)

VIEW_DATA = {
    "bvid": "BV1xx411c7mD",
    "aid": 170001,
    "cid": 279786,
    "title": "测试视频标题",
    "desc": "简介",
    "pic": "https://i0.hdslb.com/bfs/archive/test.jpg",
    "duration": 125,
    "pubdate": 1700000000,
    "tname": "科技",
    "videos": 3,
    "pages": [
        {"cid": 279786, "part": "第一部分", "duration": 65},
        {"cid": 279787, "part": "第二部分", "duration": 60},
        {"cid": 279788, "part": "第三部分", "duration": 55},
    ],
    "owner": {"mid": 123, "name": "测试UP主", "face": "https://i0.hdslb.com/bfs/face/a.jpg"},
    "stat": {"view": 1, "danmaku": 2, "reply": 3, "favorite": 4, "coin": 5, "share": 6, "like": 7},
}
SINGLE_PAGE_VIEW_DATA = {**VIEW_DATA, "videos": 1, "pages": [VIEW_DATA["pages"][0]]}


class FakeContext:
    def __init__(self) -> None:
        self.sent = []
        self.llm_calls = 0

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))

    async def get_current_chat_provider_id(self, umo=None):
        return "fake-provider"

    async def llm_generate(self, **_kwargs):
        self.llm_calls += 1

        class _Response:
            completion_text = "这是模型生成的概要"

        return _Response()


class FakeEvent:
    sender_id_for_test = "10001"

    def __init__(self, message: str = "", sender: str = "10001") -> None:
        self.message_str = message
        self.unified_msg_origin = "fake:GroupMessage:1"
        self.stopped = False
        self.results = []
        self.direct_sent = []
        self.message_obj = type("Obj", (), {"raw_message": message, "message": []})()

    def get_messages(self):
        return []

    def get_sender_id(self):
        return self.sender_id_for_test

    def get_self_id(self):
        return "bot"

    def is_admin(self):
        return False

    def plain_result(self, text):
        self.results.append(("plain", text))
        return text

    def chain_result(self, chain):
        self.results.append(("chain", chain))
        return chain

    async def send(self, message):
        self.direct_sent.append(message)

    def stop_event(self):
        self.stopped = True


class _AdminFakeEvent(FakeEvent):
    def is_admin(self):
        return True


def make_plugin(**config) -> PLUGIN.BilibiliParserPlugin:
    settings = {
        "enable_ai_summary": False,
        "enable_manual_summary": False,
        "card_cache_seconds": 300,
        "video_cache_seconds": 300,
        "summary_cache_seconds": 86400,
    }
    settings.update(config)
    return PLUGIN.BilibiliParserPlugin(FakeContext(), settings)


async def _drain(generator) -> None:
    async for _result in generator:
        pass


class CardRenderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plugin = make_plugin()
        self.plugin.html_render = self._html_render
        self.plugin._client.fetch_image_data_uri = self._fetch_image

    async def _html_render(self, template, data, return_url=True, options=None):
        html = Template(template).render(**data)
        path = Path(self.tmp.name) / f"card_{len(os.listdir(self.tmp.name))}.jpg"
        path.write_text(html, encoding="utf-8")
        return str(path)

    async def _fetch_image(self, url, **_kwargs):
        return "" if not url else "data:image/jpeg;base64,AAAA"

    def test_video_card_lists_parts_for_multi_p(self):
        video = MODELS.video_from_view_data(VIEW_DATA)
        path = asyncio.run(self.plugin._render_card(video))
        html = Path(path).read_text(encoding="utf-8")
        self.assertIn("分 P 列表", html)
        self.assertIn("第一部分", html)
        self.assertIn("第三部分", html)

    def test_single_page_video_omits_part_list(self):
        video = MODELS.video_from_view_data(SINGLE_PAGE_VIEW_DATA)
        path = asyncio.run(self.plugin._render_card(video))
        html = Path(path).read_text(encoding="utf-8")
        self.assertNotIn("分 P 列表", html)

    def test_video_card_marks_the_current_part(self):
        video = MODELS.video_from_view_data(VIEW_DATA)
        path = asyncio.run(self.plugin._render_card(video, 2))
        html = Path(path).read_text(encoding="utf-8")
        self.assertIn("当前 P2", html)
        self.assertIn('class="part-item part-current"', html)

    def test_single_page_video_has_no_current_part_marker(self):
        video = MODELS.video_from_view_data(SINGLE_PAGE_VIEW_DATA)
        path = asyncio.run(self.plugin._render_card(video))
        html = Path(path).read_text(encoding="utf-8")
        self.assertNotIn('class="part-item part-current"', html)

    def test_video_card_hides_empty_or_dash_description_section(self):
        for desc in ("", "-", "x"):
            with self.subTest(desc=desc):
                self.plugin._card_cache.clear()
                video = MODELS.video_from_view_data({**SINGLE_PAGE_VIEW_DATA, "desc": desc})
                path = asyncio.run(self.plugin._render_card(video))
                html = Path(path).read_text(encoding="utf-8")
                self.assertNotIn("视频简介", html)

        self.plugin._card_cache.clear()
        video = MODELS.video_from_view_data({**SINGLE_PAGE_VIEW_DATA, "desc": "完整简介"})
        path = asyncio.run(self.plugin._render_card(video))
        html = Path(path).read_text(encoding="utf-8")
        self.assertIn("视频简介", html)
        self.assertIn("完整简介", html)


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.plugin = make_plugin(enable_ai_summary=True)

    def test_summary_is_cached_between_parses(self):
        subtitle_calls = []

        async def fake_subtitle(video, **_kwargs):
            subtitle_calls.append(video.bvid)
            return "可用的字幕文本"

        self.plugin._client.fetch_public_subtitle = fake_subtitle
        video = MODELS.video_from_view_data(VIEW_DATA)
        event = FakeEvent()

        first = asyncio.run(self.plugin._with_optional_summary(event, video))
        second = asyncio.run(self.plugin._with_optional_summary(event, video))

        self.assertEqual(first.summary, "这是模型生成的概要")
        self.assertEqual(second.summary, "这是模型生成的概要")
        self.assertEqual(len(subtitle_calls), 1)
        self.assertEqual(self.plugin.context.llm_calls, 1)

    def test_summary_is_not_hard_truncated_when_exceeding_max_chars(self):
        plugin = make_plugin(enable_ai_summary=True, summary_max_chars=80)
        long_summary = "这是一段超过八十个字的完整视频总结。" * 10

        async def fake_llm(**_kwargs):
            return type("_Response", (), {"completion_text": long_summary})()

        async def fake_subtitle(_video, **_kwargs):
            return "可用的字幕文本"

        plugin.context.llm_generate = fake_llm
        plugin._client.fetch_public_subtitle = fake_subtitle
        video = MODELS.video_from_view_data(VIEW_DATA)
        result = asyncio.run(plugin._with_optional_summary(FakeEvent(), video))
        self.assertEqual(result.summary, long_summary)
        self.assertFalse(result.summary.endswith("…"))

    def test_empty_subtitle_is_not_poisoning_summary_cache(self):
        calls = 0

        async def fake_subtitle(video, **_kwargs):
            nonlocal calls
            calls += 1
            return "" if calls == 1 else "第二次拉到了字幕"

        self.plugin._client.fetch_public_subtitle = fake_subtitle
        video = MODELS.video_from_view_data(VIEW_DATA)
        event = FakeEvent()

        first = asyncio.run(self.plugin._with_optional_summary(event, video))
        second = asyncio.run(self.plugin._with_optional_summary(event, video))
        self.assertEqual(first.summary, "")
        self.assertEqual(second.summary, "这是模型生成的概要")
        self.assertEqual(calls, 2)

    def test_manual_summary_command_bypasses_the_global_switch(self):
        async def fake_subtitle(video, **_kwargs):
            return "可用的字幕文本"

        async def fake_resolve(reference):
            return PLUGIN.ResolvedVideo("bvid", reference.value)

        self.plugin._client.fetch_public_subtitle = fake_subtitle
        self.plugin._client.resolve_reference = fake_resolve
        video = MODELS.video_from_view_data(VIEW_DATA)

        async def fake_video_info(_resolved):
            return video

        self.plugin._get_video_info = fake_video_info

        event = FakeEvent()
        text = asyncio.run(
            self.plugin._handle_manual_summary(event, "BV1xx411c7mD")
        )
        self.assertIn("【B站视频概要】测试视频标题", text)
        self.assertIn("这是模型生成的概要", text)

    def test_manual_summary_disabled_returns_no_match(self):
        plugin = make_plugin(enable_ai_summary=False)
        self.assertIsNone(plugin._parse_summary_command("视频总结 BV1xx411c7mD"))

    def test_manual_summary_enabled_parses_target(self):
        plugin = make_plugin(enable_manual_summary=True)
        self.assertEqual(
            plugin._parse_summary_command("视频总结 BV1xx411c7mD"), "BV1xx411c7mD"
        )
        self.assertEqual(plugin._parse_summary_command("视频总结"), "")


class MessageHandlingTests(unittest.TestCase):
    def test_plain_chat_and_non_video_links_are_not_consumed(self):
        for message in (
            "大家晚上好",
            "https://live.bilibili.com/12345",
            "https://www.bilibili.com/read/cv300010",
            "https://space.bilibili.com/13157457",
        ):
            with self.subTest(message=message):
                plugin = make_plugin()
                event = FakeEvent(message)

                async def run():
                    async for _ in plugin.on_message(event):
                        pass
                    await plugin.terminate()

                asyncio.run(run())
                self.assertFalse(event.stopped)
                self.assertEqual(event.results, [])

    def test_non_video_short_link_is_silently_ignored(self):
        async def run():
            plugin = make_plugin()

            async def fake_resolve(ref):
                raise PLUGIN.NonVideoBilibiliError("非视频")

            plugin._client.resolve_reference = fake_resolve
            event = FakeEvent("https://b23.tv/live123")
            results = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, results

        event, results = asyncio.run(run())
        self.assertFalse(event.stopped)
        self.assertEqual(results, [])

    def test_quoting_bilibili_card_link_or_bot_image_does_not_trigger(self):
        from test_qq_card import QQ_OFFICIAL_BILI_CARD

        class _ReplyComp:
            type = "Reply"

            def __init__(self, chain, message_str=""):
                self.id = "REFIDX_av12345"
                self.chain = chain
                self.message_str = message_str

        class _ImageComp:
            type = "Image"

            def __init__(self, url):
                self.url = url

        class _PlainComp:
            type = "Plain"

            def __init__(self, text):
                self.text = text

        class _RawQQMsg:
            def __init__(self, quoted_content):
                self.id = "ROBOT1.0_av12345"
                self.msg_elements = [{"content": quoted_content}]
                self.raw_data = {"id": "ROBOT1.0_BV1xx411c7mD", "content": "哈哈"}

        # Case 1: quoting a QQ mini-program Bilibili card (even if message_str got polluted by str(Reply))
        # Case 2: quoting a Bilibili link
        # Case 3: quoting a bot-sent image + video URL
        cases = [
            (
                "type=<ComponentType.Reply: 'Reply'> message_str='[卡片消息] 小程序\\nsource: 哔哩哔哩\\ntitle: 某视频' [表情:捂脸]",
                [_ReplyComp([_PlainComp(QQ_OFFICIAL_BILI_CARD)], QQ_OFFICIAL_BILI_CARD), _PlainComp("[表情:捂脸]")],
                _RawQQMsg(QQ_OFFICIAL_BILI_CARD),
            ),
            (
                "看看",
                [_ReplyComp([_PlainComp("https://b23.tv/1M9cbZX")], "https://b23.tv/1M9cbZX"), _PlainComp("看看")],
                _RawQQMsg("https://b23.tv/1M9cbZX"),
            ),
            (
                "笑死",
                [
                    _ReplyComp(
                        [
                            _ImageComp("https://multimedia.nt.qq.com.cn/BV1xx411c7mD"),
                            _PlainComp("【UP主更新】某某 发布了新视频\n视频链接：https://www.bilibili.com/video/BV1xx411c7mD"),
                        ]
                    ),
                    _PlainComp("笑死"),
                ],
                _RawQQMsg("【UP主更新】视频链接：https://www.bilibili.com/video/BV1xx411c7mD"),
            ),
        ]

        for msg_text, parts, raw in cases:
            with self.subTest(msg_text=msg_text):
                async def run():
                    plugin = make_plugin(enable_qq_card_title_search=True)
                    event = FakeEvent(msg_text)
                    event.get_messages = lambda: parts
                    event.message_obj = type("Obj", (), {"raw_message": raw, "message": parts})()
                    res = [r async for r in plugin.on_message(event)]
                    await plugin.terminate()
                    return event, res

                event, res = asyncio.run(run())
                self.assertFalse(event.stopped)
                self.assertEqual(res, [])

    def test_quoting_other_message_still_parses_new_link_in_current_text(self):
        class _ReplyComp:
            type = "Reply"

            def __init__(self, text):
                self.chain = [_PlainComp(text)]
                self.message_str = text

        class _PlainComp:
            type = "Plain"

            def __init__(self, text):
                self.text = text

        async def run():
            plugin = make_plugin(render_mode="text", duplicate_window_seconds=0)

            async def fake_fetch(_resolved):
                return MODELS.video_from_view_data(VIEW_DATA)

            plugin._client.fetch_video_info = fake_fetch
            parts = [_ReplyComp("普通聊天"), _PlainComp("看这个 BV1xx411c7mD")]
            event = FakeEvent("看这个 BV1xx411c7mD")
            event.get_messages = lambda: parts
            event.message_obj = type("Obj", (), {"raw_message": None, "message": parts})()
            res = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, res

        event, res = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(len(res), 1)

    def test_bare_invalid_aid_error_is_ignored_silently(self):
        async def run():
            plugin = make_plugin(show_error_message=True, duplicate_window_seconds=0)

            async def fake_fetch(_resolved):
                raise PLUGIN.BilibiliApiError("B 站接口错误 -400：请求错误")

            plugin._client.fetch_video_info = fake_fetch
            event = FakeEvent("这台设备用的是 av12 协议")
            res = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, res

        event, res = asyncio.run(run())
        self.assertFalse(event.stopped)
        self.assertEqual(res, [])

    def test_extra_links_are_reported_instead_of_dropped_silently(self):
        plugin = make_plugin(max_links_per_message=1)

        async def fake_handle_video(event, reference):
            return True, f"已解析 {reference.value}"

        plugin._handle_video = fake_handle_video
        event = FakeEvent(
            "https://www.bilibili.com/video/BV1xx411c7mD "
            "https://www.bilibili.com/video/BV1xx411c7mE "
            "https://www.bilibili.com/video/BV1xx411c7mF"
        )

        async def run():
            async for _ in plugin.on_message(event):
                pass
            await plugin.terminate()

        asyncio.run(run())
        text = "\n".join(item[1] for item in event.results)
        self.assertIn("只解析了前 1 个", text)
        self.assertIn("剩余 2 个", text)

    def test_bypass_astrbot_reply_sends_directly_via_event_send(self):
        async def run():
            plugin = make_plugin(
                render_mode="text",
                bypass_astrbot_reply=True,
                duplicate_window_seconds=0,
            )

            async def fake_fetch(_resolved):
                return MODELS.video_from_view_data(VIEW_DATA)

            plugin._client.fetch_video_info = fake_fetch
            event = FakeEvent("https://www.bilibili.com/video/BV1xx411c7mD")
            yielded = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, yielded

        event, yielded = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(yielded, [])
        self.assertEqual(event.results, [])
        self.assertEqual(len(event.direct_sent), 1)
        self.assertIn("测试视频标题", event.direct_sent[0][0].text)
        self.assertNotIn("https://www.bilibili.com/video/", event.direct_sent[0][0].text)

    def test_send_video_url_toggle(self):
        async def run(send_url: bool):
            plugin = make_plugin(
                render_mode="text",
                send_video_url=send_url,
                duplicate_window_seconds=0,
            )

            async def fake_fetch(_resolved):
                return MODELS.video_from_view_data(VIEW_DATA)

            plugin._client.fetch_video_info = fake_fetch
            event = FakeEvent("https://www.bilibili.com/video/BV1xx411c7mD")
            yielded = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return yielded

        without_url = asyncio.run(run(False))
        with_url = asyncio.run(run(True))
        self.assertNotIn("https://www.bilibili.com/video/", without_url[0])
        self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD", with_url[0])

    def test_cached_card_hit_skips_comments_and_rerender(self):
        async def run():
            plugin = make_plugin(
                enable_ai_summary=True,
                duplicate_window_seconds=0,
            )
            with TemporaryDirectory() as tmp:
                plugin.html_render = lambda *args, **kwargs: None
                comment_calls = 0
                subtitle_calls = 0
                render_calls = 0

                async def fake_fetch(_resolved):
                    return MODELS.video_from_view_data(VIEW_DATA)

                async def fake_subtitle(_video, **_kwargs):
                    nonlocal subtitle_calls
                    subtitle_calls += 1
                    return "一段可用字幕"

                async def fake_comments(_video, **_kwargs):
                    nonlocal comment_calls
                    comment_calls += 1
                    return []

                async def fake_render(template, data, return_url=False, options=None):
                    nonlocal render_calls
                    render_calls += 1
                    card = Path(tmp) / f"card_{render_calls}.jpg"
                    card.write_text("img", encoding="utf-8")
                    return str(card)

                async def fake_image(_url, **_kwargs):
                    return "data:image/jpeg;base64,AAAA"

                plugin._client.fetch_video_info = fake_fetch
                plugin._client.fetch_public_subtitle = fake_subtitle
                plugin._client.fetch_featured_comments = fake_comments
                plugin._client.fetch_image_data_uri = fake_image
                plugin.html_render = fake_render

                first_event = FakeEvent("https://www.bilibili.com/video/BV1xx411c7mD")
                first_res = [r async for r in plugin.on_message(first_event)]
                second_event = FakeEvent("https://www.bilibili.com/video/BV1xx411c7mD")
                second_res = [r async for r in plugin.on_message(second_event)]

                await plugin.terminate()
                return subtitle_calls, comment_calls, render_calls, first_res, second_res

        subtitle_calls, comment_calls, render_calls, first_res, second_res = asyncio.run(run())
        self.assertEqual(subtitle_calls, 1)
        self.assertEqual(comment_calls, 1)
        self.assertEqual(render_calls, 1)
        self.assertEqual(len(first_res), 1)
        self.assertEqual(len(second_res), 1)

    def test_default_uses_official_reply_pipeline(self):
        async def run():
            plugin = make_plugin(
                render_mode="text",
                duplicate_window_seconds=0,
            )

            async def fake_fetch(_resolved):
                return MODELS.video_from_view_data(VIEW_DATA)

            plugin._client.fetch_video_info = fake_fetch
            event = FakeEvent("https://www.bilibili.com/video/BV1xx411c7mD")
            yielded = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, yielded

        event, yielded = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(len(yielded), 1)
        self.assertEqual(event.direct_sent, [])

    def test_terminate_deletes_rendered_card_files(self):
        plugin = make_plugin()
        with TemporaryDirectory() as tmp:
            card = Path(tmp) / "card.jpg"
            card.write_text("x", encoding="utf-8")
            plugin._card_cache.put("k", str(card), 300)

            async def fake_close():
                return None

            plugin._client.close = fake_close
            asyncio.run(plugin.terminate())

            self.assertFalse(card.exists())
            self.assertEqual(len(plugin._card_cache), 0)


class AuthCommandRuntimeTests(unittest.TestCase):
    def test_non_admin_is_rejected(self):
        async def run():
            plugin = make_plugin()
            event = FakeEvent("B站登录 状态")
            results = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, results

        event, results = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(results, ["仅管理员可使用 B 站登录管理命令。"])

    def test_admin_qr_login_refresh_and_logout_lifecycle(self):
        from bilibili_parser.auth import (
            BilibiliCredentials,
            NavUserInfo,
            QRCodePollResult,
            QRCodeSession,
        )

        async def run():
            plugin = make_plugin(bilibili_sessdata="manual_fallback_sess")
            self.assertEqual(plugin._client._sessdata, "manual_fallback_sess")

            async def fake_generate():
                return QRCodeSession(
                    url="https://passport.bilibili.com/scan?k=demo",
                    qrcode_key="demo_key",
                )

            poll_results = iter(
                [
                    QRCodePollResult(
                        "success",
                        "登录成功",
                        BilibiliCredentials(
                            sessdata="qr_sess",
                            bili_jct="qr_jct",
                            dedeuserid="42",
                            refresh_token="qr_rt",
                            updated_at=1700000000.0,
                            source="qrcode",
                        ),
                    )
                ]
            )

            async def fake_poll(key: str):
                self.assertEqual(key, "demo_key")
                return next(poll_results)

            async def fake_nav(creds):
                return NavUserInfo(
                    is_login=True, uname="管理员账号", mid=42, vip_label="大会员"
                )

            async def fake_check_and_refresh(creds, *, force=False):
                return True, BilibiliCredentials(
                    sessdata="refreshed_sess",
                    bili_jct="refreshed_jct",
                    dedeuserid="42",
                    refresh_token="refreshed_rt",
                    updated_at=1700000100.0,
                    source="refreshed",
                )

            plugin._auth_client.generate_qrcode = fake_generate
            plugin._auth_client.poll_qrcode = fake_poll
            plugin._auth_client.fetch_nav_user = fake_nav
            plugin._auth_client.check_and_refresh = fake_check_and_refresh

            login_event = _AdminFakeEvent("B站登录 扫码")
            login_results = [r async for r in plugin.on_message(login_event)]
            self.assertEqual(len(login_results), 1)
            self.assertEqual(login_results[0][0]["type"], "image")
            qr_file = Path(login_results[0][0]["data"]["file"])
            self.assertTrue(qr_file.exists())

            plugin._qr_login_task.cancel()
            try:
                await plugin._qr_login_task
            except asyncio.CancelledError:
                pass
            await plugin._poll_qr_login(
                login_event.unified_msg_origin,
                "demo_key",
                qr_file,
                poll_interval=0.0,
                timeout_seconds=5.0,
            )
            self.assertFalse(qr_file.exists())
            self.assertEqual(plugin._client._sessdata, "qr_sess")
            self.assertIn("扫码登录成功", plugin.context.sent[-1][1][0].text)

            status_event = _AdminFakeEvent("B站登录 状态")
            status_results = [r async for r in plugin.on_message(status_event)]
            self.assertIn("管理员账号", status_results[0])
            self.assertIn("自动刷新：支持", status_results[0])

            refresh_event = _AdminFakeEvent("B站登录 刷新")
            refresh_results = [r async for r in plugin.on_message(refresh_event)]
            self.assertEqual(refresh_results, ["B 站 Cookie 已刷新并保存。"])
            self.assertEqual(plugin._client._sessdata, "refreshed_sess")

            logout_event = _AdminFakeEvent("B站登录 退出")
            logout_results = [r async for r in plugin.on_message(logout_event)]
            self.assertIn("回退使用配置中的 bilibili_sessdata", logout_results[0])
            self.assertEqual(plugin._client._sessdata, "manual_fallback_sess")

            await plugin.terminate()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
