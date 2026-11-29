"""Runtime tests for main.py.

The older contract tests only grep main.py for source strings, so they cannot
see an AttributeError that happens while a card is built. These tests import
the real main.py against a stubbed astrbot, render the real Jinja templates and
assert on the produced HTML.
"""

import asyncio
import os
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from jinja2 import Template

from astrbot_stub import load_plugin_main

PLUGIN = load_plugin_main()
MODELS = __import__(
    "astrbot_plugin_bilibili_media_parser.bilibili_parser.models",
    fromlist=["models"],
)
EXTRACTOR = __import__(
    "astrbot_plugin_bilibili_media_parser.bilibili_parser.extractor",
    fromlist=["extractor"],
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

ARTICLE_DATA = {
    "id": 300010,
    "title": "测试专栏",
    "summary": "专栏摘要",
    "banner_url": "https://i0.hdslb.com/bfs/article/cover.jpg",
    "category": {"name": "科技"},
    "author": {"name": "专栏作者", "mid": 555, "face": "https://i0.hdslb.com/bfs/face/b.jpg"},
    "publish_time": 1700000000,
    "words": 1200,
    "stats": {"view": 10, "like": 20, "coin": 30, "favorite": 40, "reply": 50, "share": 60},
    "tags": [{"name": "标签一"}],
    "content": "<p>正文第一段</p>",
}

LIVE_DATA = {
    "room_id": 5440,
    "title": "测试直播间",
    "uid": 9617619,
    "user_name": "主播",
    "user_cover": "https://i0.hdslb.com/bfs/live/cover.jpg",
    "online": 1200,
    "live_status": 1,
    "area_name": "歌会",
    "parent_area_name": "娱乐",
    "description": "直播简介",
    "tags": "虚拟,歌会",
}

BANGUMI_DATA = {
    "season_id": 42202,
    "title": "测试番剧",
    "evaluate": "剧集简介",
    "cover": "https://i0.hdslb.com/bfs/bangumi/cover.jpg",
    "total": 2,
    "areas": [{"name": "日本"}],
    "new_ep": {"desc": "更新至2集"},
    "up_info": {"uname": "哔哩哔哩", "mid": 73, "face": "https://i0.hdslb.com/bfs/face/c.jpg"},
    "stat": {"views": 100, "danmakus": 10, "favorite": 20, "reply": 30, "coins": 40},
    "episodes": [
        {"ep_id": 1001, "title": "第1话", "long_title": "开端"},
        {"ep_id": 1002, "title": "第2话", "long_title": "结局"},
    ],
}

DYNAMIC_STATE_TWO_PICS = {
    "id": "967717348014293017",
    "detail": {
        "modules": [
            {
                "module_type": "MODULE_TYPE_AUTHOR",
                "module_author": {
                    "name": "动态作者",
                    "mid": 645769214,
                    "face": "https://i2.hdslb.com/bfs/face/f.jpg",
                    "pub_ts": 1724152653,
                },
            },
            {
                "module_type": "MODULE_TYPE_CONTENT",
                "module_content": {
                    "paragraphs": [
                        {
                            "text": {
                                "nodes": [
                                    {
                                        "type": "TEXT_NODE_TYPE_WORD",
                                        "word": {"words": "动态正文内容"},
                                    }
                                ]
                            }
                        }
                    ]
                },
            },
            {
                "module_type": "MODULE_TYPE_TOP",
                "module_top": {
                    "display": {
                        "album": {
                            "pics": [
                                {"url": "https://i0.hdslb.com/bfs/new_dyn/pic0.jpg"},
                                {"url": "https://i0.hdslb.com/bfs/new_dyn/pic1.jpg"},
                                {"url": "https://i0.hdslb.com/bfs/new_dyn/pic2.jpg"},
                            ]
                        }
                    }
                },
            },
            {
                "module_type": "MODULE_TYPE_STAT",
                "module_stat": {
                    "like": {"count": 73},
                    "comment": {"count": 43},
                    "forward": {"count": 2},
                    "favorite": {"count": 28},
                },
            },
        ]
    },
}

USER_DATA = {
    "card": {
        "mid": "13157457",
        "name": "某UP主",
        "face": "https://i0.hdslb.com/bfs/face/u.jpg",
        "sign": "一个做视频的人",
        "fans": 12000,
        "attention": 88,
        "level_info": {"current_level": 6},
        "official": {"title": "认证机构", "type": 1},
    },
    "follower": 12345,
    "archive_count": 120,
    "like_num": 456789,
}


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
    def __init__(self, message: str = "", sender: str = "10001") -> None:
        self.message_str = message
        self.unified_msg_origin = "fake:GroupMessage:1"
        self.stopped = False
        self.results = []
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

    def stop_event(self):
        self.stopped = True


FakeEvent.sender_id_for_test = "10001"


def make_plugin(**config) -> PLUGIN.BilibiliParserPlugin:
    settings = {
        "enable_video_download": False,
        "enable_audio_download": False,
        "enable_ai_summary": False,
        "enable_live_monitor": False,
        "enable_live_end_notify": False,
        "enable_manual_summary": False,
        "card_cache_seconds": 300,
        "video_cache_seconds": 300,
        "summary_cache_seconds": 86400,
    }
    settings.update(config)
    return PLUGIN.BilibiliParserPlugin(FakeContext(), settings)


class CardRenderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plugin = make_plugin()
        self.plugin.html_render = self._html_render
        self.plugin._client.fetch_image_data_uri = self._fetch_image

    async def _html_render(self, template, data, return_url=True, options=None):
        # AstrBot 渲染时不自动转义，插件自己 escape 了所有取值。
        html = Template(template).render(**data)
        path = Path(self.tmp.name) / f"card_{len(os.listdir(self.tmp.name))}.jpg"
        path.write_text(html, encoding="utf-8")
        return str(path)

    async def _fetch_image(self, url, **_kwargs):
        return "" if not url else "data:image/jpeg;base64,AAAA"

    def render_content(self, kind, info):
        path = asyncio.run(self.plugin._render_content_card(kind, info))
        return Path(path).read_text(encoding="utf-8")

    def test_every_content_kind_renders_a_card(self):
        cases = {
            "专栏": MODELS.article_from_api_data(ARTICLE_DATA),
            "直播": MODELS.live_from_api_data(LIVE_DATA),
            "番剧": MODELS.bangumi_from_api_data(BANGUMI_DATA, ep_id=1002),
            "动态": MODELS.dynamic_from_page_state(DYNAMIC_STATE_TWO_PICS),
            "UP 主": MODELS.user_from_card_data(USER_DATA, mid=13157457),
        }
        kinds = {"article": "专栏", "live": "直播", "ep": "番剧", "dynamic": "动态", "user": "UP 主"}
        for kind, label in kinds.items():
            with self.subTest(kind=kind):
                html = self.render_content(kind, cases[label])
                self.assertIn("<html", html)
                self.assertIn("topbar", html)

    def test_dynamic_card_renders_cover_and_gallery_without_duplicates(self):
        dynamic = MODELS.dynamic_from_page_state(DYNAMIC_STATE_TWO_PICS)
        self.assertEqual(dynamic.cover_url, "https://i0.hdslb.com/bfs/new_dyn/pic0.jpg")
        html = self.render_content("dynamic", dynamic)
        self.assertIn("B站动态解析", html)
        self.assertIn('class="gallery"', html)
        # 封面已经用了第 1 张，图集只应剩下 2 张。
        gallery = html.split('class="gallery"', 1)[1].split("</div>", 1)[0]
        self.assertEqual(gallery.count("<img"), 2)

    def test_user_card_omits_cover_placeholder(self):
        user = MODELS.user_from_card_data(USER_DATA, mid=13157457)
        html = self.render_content("user", user)
        self.assertIn("B站UP主解析", html)
        self.assertIn("某UP主", html)
        self.assertIn("1.2万", html)
        self.assertNotIn("封面暂时无法加载", html)

    def test_cover_placeholder_still_shown_when_download_fails(self):
        live = MODELS.live_from_api_data(LIVE_DATA)

        async def broken_image(url, **_kwargs):
            return ""

        self.plugin._client.fetch_image_data_uri = broken_image
        html = self.render_content("live", live)
        self.assertIn("封面暂时无法加载", html)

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

    def test_favlist_renders_a_card(self):
        favlist = MODELS.favlist_from_api_data(
            {
                "media": {
                    "id": 123456,
                    "title": "收藏夹标题",
                    "cover": "https://i0.hdslb.com/bfs/fav/cover.jpg",
                    "intro": "收藏夹简介",
                    "media_count": 2,
                    "upper": {"mid": 13157457, "name": "收藏夹主人"},
                },
                "medias": [
                    {"title": "视频一", "bvid": "BV1", "duration": 100},
                    {"title": "视频二", "bvid": "BV2", "duration": 200},
                ],
            },
            media_id=123456,
        )
        html = self.render_content("favlist", favlist)
        self.assertIn("B站收藏夹解析", html)
        self.assertIn("收藏夹标题", html)
        self.assertIn("视频一", html)

    def test_collection_renders_a_card(self):
        collection = MODELS.collection_from_api_data(
            {
                "meta": {
                    "season_id": 4523,
                    "mid": 521722088,
                    "title": "合集标题",
                    "cover": "https://i0.hdslb.com/bfs/archive/cover.jpg",
                    "description": "合集简介",
                    "total": 175,
                },
                "archives": [
                    {"bvid": "BV1", "title": "第1集", "duration": 184},
                    {"bvid": "BV2", "title": "第2集", "duration": 190},
                ],
                "page": {"total": 175},
            },
            season_id=4523,
        )
        html = self.render_content("season", collection)
        self.assertIn("B站合集解析", html)
        self.assertIn("合集标题", html)
        self.assertIn("第1集", html)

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
        # 单 P 视频不渲染分 P 列表，也就不会有高亮标记。
        self.assertNotIn('class="part-item part-current"', html)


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
        asyncio.run(
            _drain(self.plugin._handle_manual_summary(event, "BV1xx411c7mD"))
        )
        text = "\n".join(item[1] for item in event.results)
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
        self.assertIsNone(plugin._parse_summary_command("视频下载 123456"))


async def _drain(generator) -> None:
    async for _result in generator:
        pass


class MessageHandlingTests(unittest.TestCase):
    def test_download_command_tolerates_surrounding_whitespace(self):
        plugin = make_plugin(enable_video_download=True)
        event = FakeEvent("视频下载 123456 ")

        async def run():
            async for _ in plugin.on_message(event):
                pass

        asyncio.run(run())
        self.assertTrue(event.stopped, "命令没有被识别，事件也没有被终止")
        text = "\n".join(item[1] for item in event.results)
        self.assertIn("编号", text)

    def test_plain_chat_message_is_not_consumed(self):
        plugin = make_plugin()
        event = FakeEvent("大家晚上好")

        async def run():
            async for _ in plugin.on_message(event):
                pass

        asyncio.run(run())
        self.assertFalse(event.stopped)
        self.assertEqual(event.results, [])

    def test_extra_links_are_reported_instead_of_dropped_silently(self):
        plugin = make_plugin(max_links_per_message=1)

        async def fake_dispatch(event, reference):
            yield event.plain_result(f"已解析 {reference.value}")

        plugin._dispatch_reference = fake_dispatch
        event = FakeEvent(
            "https://www.bilibili.com/video/BV1xx411c7mD "
            "https://www.bilibili.com/video/BV1xx411c7mE "
            "https://www.bilibili.com/video/BV1xx411c7mF"
        )

        async def run():
            async for _ in plugin.on_message(event):
                pass

        asyncio.run(run())
        text = "\n".join(item[1] for item in event.results)
        self.assertIn("只解析了前 1 个", text)
        self.assertIn("剩余 2 个", text)


class RoutingTests(unittest.TestCase):
    def test_space_link_routes_to_the_content_card_flow(self):
        plugin = make_plugin()
        seen = []

        async def fake_content_card(event, reference, **kwargs):
            seen.append(reference.kind)
            yield event.plain_result("ok")

        plugin._handle_content_card = fake_content_card
        event = FakeEvent()
        reference = EXTRACTOR.VideoReference("user", "13157457")
        asyncio.run(_drain(plugin._dispatch_reference(event, reference)))
        self.assertEqual(seen, ["user"])

    def test_live_monitor_starts_without_any_message(self):
        async def run():
            plugin = make_plugin(enable_live_monitor=True)
            self.assertIsNotNone(plugin._live_monitor_task)
            self.assertFalse(plugin._live_monitor_task.done())
            plugin._live_monitor_task.cancel()
            try:
                await plugin._live_monitor_task
            except asyncio.CancelledError:
                pass

        asyncio.run(run())

    def test_live_monitor_stays_stopped_when_disabled(self):
        async def run():
            plugin = make_plugin()
            self.assertIsNone(plugin._live_monitor_task)

        asyncio.run(run())


class DownloadSlotTests(unittest.TestCase):
    def test_queue_wait_releases_on_cancel(self):
        plugin = make_plugin(video_download_max_concurrency=1)

        async def run():
            await plugin._download_semaphore.acquire()
            job = PLUGIN.DownloadJob(
                time.monotonic(), 1, cancel_event=asyncio.Event()
            )
            task = asyncio.create_task(plugin._acquire_download_slot(job))
            # 至少走完一轮 0.5 秒 wait_for 超时，覆盖排队轮询分支。
            await asyncio.sleep(0.7)
            job.cancel_event.set()
            return await task

        self.assertFalse(asyncio.run(run()))


class DownloadStatusTests(unittest.TestCase):
    def _status_text(self, plugin, job):
        event = FakeEvent()
        plugin._download_jobs[plugin._download_key(event)] = job
        results = asyncio.run(_collect(plugin._handle_download_status(event)))
        return "\n".join(results)

    def test_status_reports_percentage_and_sizes(self):
        plugin = make_plugin()
        job = PLUGIN.DownloadJob(time.monotonic(), 1, state="downloading")
        job.received_bytes = 5 * 1024 * 1024
        job.total_bytes = 10 * 1024 * 1024
        text = self._status_text(plugin, job)
        self.assertIn("进度 50%", text)
        self.assertIn("5 MB", text)
        self.assertIn("10 MB", text)

    def test_status_without_total_shows_downloaded_size(self):
        plugin = make_plugin()
        job = PLUGIN.DownloadJob(time.monotonic(), 1, state="downloading")
        job.received_bytes = 2048
        job.total_bytes = 0
        text = self._status_text(plugin, job)
        self.assertIn("已下载 2 KB", text)

    def test_terminate_deletes_rendered_card_files(self):
        plugin = make_plugin()
        with TemporaryDirectory() as tmp:
            card = Path(tmp) / "card.jpg"
            card.write_text("x", encoding="utf-8")
            now = time.monotonic()
            plugin._card_cache["k"] = (now, str(card), now + 300)

            async def fake_close():
                return None

            plugin._client.close = fake_close
            asyncio.run(plugin.terminate())

            self.assertFalse(card.exists())
            self.assertEqual(plugin._card_cache, {})


class LiveNoticeTests(unittest.TestCase):
    def test_live_start_notice_uses_template_and_at_all(self):
        async def run():
            plugin = make_plugin(
                enable_live_monitor=True,
                live_notify_at_all=True,
                live_start_template="{up_name} 开播了：{title}",
            )
            live = MODELS.live_from_api_data(LIVE_DATA)

            async def fake_live_info(_resolved):
                return live

            async def fake_render(_kind, _info):
                return "fake-card.jpg"

            plugin._client.fetch_live_info = fake_live_info
            plugin._render_content_card = fake_render

            store = PLUGIN.LiveSubscriptionStore()
            store.add(5440, "fake:GroupMessage:1")
            await plugin._notify_live_start(store, 5440, "标题")
            plugin._live_monitor_task.cancel()
            try:
                await plugin._live_monitor_task
            except asyncio.CancelledError:
                pass
            return plugin

        plugin = asyncio.run(run())
        _umo, chain = plugin.context.sent[0]
        self.assertEqual(chain[0].type, "at")
        self.assertEqual(chain[0].qq, "all")
        self.assertEqual(chain[-1].text, "主播 开播了：标题")

    def test_live_end_notice_uses_template_without_image(self):
        plugin = make_plugin(live_end_template="[{room_id}] 下播了")
        store = PLUGIN.LiveSubscriptionStore()
        store.add(5440, "fake:GroupMessage:1")
        asyncio.run(plugin._notify_live_end(store, 5440, "标题"))
        _umo, chain = plugin.context.sent[0]
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[-1].text, "[5440] 下播了")


async def _collect(generator) -> list:
    return [item async for item in generator]


class MultiLinkDownloadCodeTests(unittest.TestCase):
    def test_each_links_code_stays_valid(self):
        async def run():
            plugin = make_plugin(
                enable_video_download=True,
                video_download_cooldown_seconds=0,
                video_download_daily_limit=0,
            )
            event = FakeEvent()
            video_a = MODELS.video_from_view_data(VIEW_DATA)
            video_b = MODELS.video_from_view_data(
                {**VIEW_DATA, "bvid": "BV1xx411c7mE", "aid": 170002}
            )
            code_a = await plugin._remember_download(event, video_a)
            code_b = await plugin._remember_download(event, video_b)
            self.assertNotEqual(code_a, code_b)
            # 两个链接的编号必须同时存在，而不是后者覆盖前者。
            self.assertEqual(len(plugin._pending_downloads), 2)

            pending_b, job_b, err_b = await plugin._claim_download(
                event, PLUGIN.DownloadCommand(code_b)
            )
            self.assertEqual(err_b, "")
            self.assertIsNotNone(job_b)
            self.assertEqual(pending_b.video.bvid, "BV1xx411c7mE")

            # 已有一个任务排队，但第一个编号本身仍被识别为有效编号。
            _p, _j, err_a = await plugin._claim_download(
                event, PLUGIN.DownloadCommand(code_a)
            )
            self.assertIn("已有下载任务", err_a)
            return plugin

        asyncio.run(run())

    def test_wrong_code_is_reported_as_incorrect(self):
        async def run():
            plugin = make_plugin(enable_video_download=True)
            event = FakeEvent()
            video = MODELS.video_from_view_data(VIEW_DATA)
            await plugin._remember_download(event, video)
            # "000000" 以 0 开头，永远不可能是生成的 6 位编号。
            _p, _j, err = await plugin._claim_download(
                event, PLUGIN.DownloadCommand("000000")
            )
            self.assertIn("编号不正确", err)
            return plugin

        asyncio.run(run())

    def test_missing_code_reports_expired(self):
        async def run():
            plugin = make_plugin(enable_video_download=True)
            event = FakeEvent()
            _p, _j, err = await plugin._claim_download(
                event, PLUGIN.DownloadCommand("123456")
            )
            self.assertIn("已失效", err)
            return plugin

        asyncio.run(run())


class DownloadCommandFormatTests(unittest.TestCase):
    def test_command_defaults_to_the_referenced_part(self):
        plugin = make_plugin(enable_video_download=True)
        video = MODELS.video_from_view_data(VIEW_DATA)
        self.assertEqual(
            plugin._format_download_command("123456", video, 2),
            "视频下载 123456 P2",
        )
        self.assertEqual(
            plugin._format_download_command("123456", video), "视频下载 123456 P1"
        )

    def test_single_page_video_omits_part_suffix(self):
        plugin = make_plugin(enable_video_download=True)
        video = MODELS.video_from_view_data(SINGLE_PAGE_VIEW_DATA)
        self.assertEqual(
            plugin._format_download_command("123456", video, 3), "视频下载 123456"
        )


class ContentManualSummaryTests(unittest.TestCase):
    def test_manual_summary_supports_article(self):
        plugin = make_plugin(enable_manual_summary=True)
        article = MODELS.article_from_api_data(ARTICLE_DATA)

        async def fake_resolve(reference):
            return PLUGIN.ResolvedVideo("article", reference.value)

        async def fake_content_info(_resolved):
            return article

        plugin._client.resolve_reference = fake_resolve
        plugin._get_content_info = fake_content_info

        event = FakeEvent()
        asyncio.run(
            _drain(
                plugin._handle_manual_summary(
                    event, "https://www.bilibili.com/read/cv300010"
                )
            )
        )
        text = "\n".join(item[1] for item in event.results)
        self.assertIn("【B站专栏概要】测试专栏", text)
        self.assertIn("这是模型生成的概要", text)

    def test_manual_summary_rejects_unsupported_kind(self):
        plugin = make_plugin(enable_manual_summary=True)
        favlist = MODELS.favlist_from_api_data(
            {"media": {"id": 1, "title": "收藏夹"}}, media_id=1
        )

        async def fake_resolve(reference):
            return PLUGIN.ResolvedVideo("favlist", reference.value)

        async def fake_content_info(_resolved):
            return favlist

        plugin._client.resolve_reference = fake_resolve
        plugin._get_content_info = fake_content_info

        event = FakeEvent()
        asyncio.run(
            _drain(
                plugin._handle_manual_summary(
                    event, "space.bilibili.com/1/favlist?fid=1"
                )
            )
        )
        text = "\n".join(item[1] for item in event.results)
        self.assertIn("暂不支持收藏夹", text)


class LiveNoticeExtraTests(unittest.TestCase):
    def test_live_end_notice_mentions_configured_members(self):
        async def run():
            plugin = make_plugin(
                enable_live_monitor=True, live_mention="10001, 10002"
            )
            store = PLUGIN.LiveSubscriptionStore()
            store.add(5440, "fake:GroupMessage:1")
            await plugin._notify_live_end(store, 5440, "标题")
            plugin._live_monitor_task.cancel()
            try:
                await plugin._live_monitor_task
            except asyncio.CancelledError:
                pass
            return plugin

        plugin = asyncio.run(run())
        _umo, chain = plugin.context.sent[0]
        self.assertEqual([part.type for part in chain], ["at", "at", "plain"])
        mentions = [part.qq for part in chain if part.type == "at"]
        self.assertEqual(mentions, ["10001", "10002"])

    def test_live_notice_is_skipped_during_quiet_hours(self):
        async def run():
            hour = datetime.now().hour
            window = f"{hour}-{(hour + 1) % 24}"
            plugin = make_plugin(
                enable_live_monitor=True, live_quiet_hours=window
            )
            store = PLUGIN.LiveSubscriptionStore()
            store.add(5440, "fake:GroupMessage:1")
            await plugin._notify_live_end(store, 5440, "标题")
            plugin._live_monitor_task.cancel()
            try:
                await plugin._live_monitor_task
            except asyncio.CancelledError:
                pass
            return plugin

        plugin = asyncio.run(run())
        self.assertEqual(plugin.context.sent, [])


class _AdminFakeEvent(FakeEvent):
    def is_admin(self):
        return True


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

            # 1. 管理员触发扫码登录（用小 poll_interval 直接执行后台轮询）
            login_event = _AdminFakeEvent("B站登录 扫码")
            login_results = [r async for r in plugin.on_message(login_event)]
            self.assertEqual(len(login_results), 1)
            self.assertEqual(login_results[0][0]["type"], "image")
            qr_file = Path(login_results[0][0]["data"]["file"])
            self.assertTrue(qr_file.exists())

            # 取消默认 3 秒睡眠的任务，直接以 0 秒间隔验证轮询逻辑。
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

            # 2. 查询状态
            status_event = _AdminFakeEvent("B站登录 状态")
            status_results = [r async for r in plugin.on_message(status_event)]
            self.assertIn("管理员账号", status_results[0])
            self.assertIn("自动刷新：支持", status_results[0])

            # 3. 手动触发刷新
            refresh_event = _AdminFakeEvent("B站登录 刷新")
            refresh_results = [r async for r in plugin.on_message(refresh_event)]
            self.assertEqual(refresh_results, ["B 站 Cookie 已刷新并保存。"])
            self.assertEqual(plugin._client._sessdata, "refreshed_sess")

            # 4. 退出登录后回退到手动配置的 bilibili_sessdata
            logout_event = _AdminFakeEvent("B站登录 退出")
            logout_results = [r async for r in plugin.on_message(logout_event)]
            self.assertIn("回退使用配置中的 bilibili_sessdata", logout_results[0])
            self.assertEqual(plugin._client._sessdata, "manual_fallback_sess")

            await plugin.terminate()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
