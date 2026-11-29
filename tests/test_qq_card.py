import asyncio
import json
import unittest
from dataclasses import dataclass

from bilibili_parser.api_client import (
    BilibiliApiClient,
    BilibiliApiError,
    ResolvedVideo,
    _pick_best_video_search_match,
)
from bilibili_parser.extractor import (
    VideoReference,
    extract_bilibili_card_title,
    extract_video_references,
)

from astrbot_stub import load_plugin_main

PLUGIN = load_plugin_main()
MODELS = PLUGIN.BilibiliParserPlugin.__module__  # unused marker

QQ_OFFICIAL_BILI_CARD = """[卡片消息] 小程序
摘要: [QQ小程序]“做生意的天才”
source: 哔哩哔哩
source_logo: http://miniapp.gtimg.cn/public/appicon/432b76be3a548fc128acaa6c1ec90131_200.jpg
title: “做生意的天才”
preview: https://qq.ugcimg.cn/v1/mtla5as167qh0qiq9lqv6q3tc3ubdbq66gui4li6dsj143ig1jlg1ce7vc4m9m9u9ua758fb7vf6akgq54jcjan38mtjsom45ksr64h1jnsq77ff11c1di065hcdkda330olc7u5qis25l08htg9jbdofg/e9vf2tsqr6j29hl2kodb3vahlc"""


@dataclass(slots=True)
class _SlottedPart:
    payload: str


class QQMiniProgramCardExtractorTests(unittest.TestCase):
    def test_extracts_title_from_qq_official_bilibili_card(self):
        self.assertEqual(extract_video_references(QQ_OFFICIAL_BILI_CARD), [])
        self.assertEqual(
            extract_bilibili_card_title(QQ_OFFICIAL_BILI_CARD),
            "“做生意的天才”",
        )

    def test_extracts_title_from_structured_json_without_url(self):
        card_json = json.dumps(
            {
                "app": "com.tencent.miniapp_01",
                "prompt": "[QQ小程序]测试视频标题",
                "meta": {
                    "detail_1": {
                        "appid": "1109937557",
                        "title": "哔哩哔哩",
                        "desc": "测试视频标题",
                    }
                },
            },
            ensure_ascii=False,
        )
        self.assertEqual(extract_bilibili_card_title(card_json), "测试视频标题")

    def test_slotted_component_is_traversed(self):
        part = _SlottedPart(payload="https://www.bilibili.com/video/BV1xx411c7mD")
        refs = extract_video_references("", [part])
        self.assertEqual(len(refs), 1)
        self.assertEqual((refs[0].kind, refs[0].value), ("bvid", "BV1xx411c7mD"))

        card_part = _SlottedPart(payload=QQ_OFFICIAL_BILI_CARD)
        self.assertEqual(
            extract_bilibili_card_title("", [card_part]),
            "“做生意的天才”",
        )

    def test_ignores_non_bilibili_cards_and_plain_chat(self):
        other_card = """[卡片消息] 小程序
摘要: [QQ小程序]某首歌
source: 网易云音乐
title: 某首歌"""
        self.assertIsNone(extract_bilibili_card_title(other_card))
        self.assertIsNone(
            extract_bilibili_card_title("我在哔哩哔哩看了个视频叫“做生意的天才”")
        )


class TitleSearchMatchTests(unittest.TestCase):
    def test_exact_match_beats_higher_play_partial_match(self):
        items = [
            {"bvid": "BV1aM1JzBEVz", "title": "完全无关的高播放视频", "play": 9999999},
            {
                "bvid": "BV1aZ1xzbE8z",
                "title": '“<em class="keyword">做生意的天才</em>”',
                "play": 5000,
            },
        ]
        self.assertEqual(
            _pick_best_video_search_match("“做生意的天才”", items),
            "BV1aZ1xzbE8z",
        )

    def test_truncated_card_title_matches_prefix(self):
        items = [
            {
                "bvid": "BV1xx411c7mD",
                "title": "这是一个超级无敌长的B站视频标题用来测试小程序卡片截断匹配",
                "play": 1200,
            }
        ]
        self.assertEqual(
            _pick_best_video_search_match("这是一个超级无敌长的B站视频标题...", items),
            "BV1xx411c7mD",
        )

    def test_rejects_unrelated_results(self):
        items = [{"bvid": "BV1xx411c7mD", "title": "今天中午吃什么", "play": 99999}]
        self.assertIsNone(_pick_best_video_search_match("“做生意的天才”", items))

    def test_api_client_resolves_title_search_reference(self):
        async def run():
            client = BilibiliApiClient()

            async def fake_ensure_buvid():
                client._buvid3 = "test_b3"

            async def fake_get_api_json(path, params):
                self.assertEqual(path, "/x/web-interface/search/type")
                self.assertEqual(params["search_type"], "video")
                return {
                    "result": [
                        {
                            "bvid": "BV1aZ1xzbE8z",
                            "title": '“<em class="keyword">做生意的天才</em>”',
                            "play": 12345,
                        }
                    ]
                }

            client._ensure_buvid = fake_ensure_buvid
            client._get_api_json = fake_get_api_json
            resolved = await client.resolve_reference(
                VideoReference("title_search", "“做生意的天才”", source="mini_program_card")
            )
            self.assertEqual(resolved, ResolvedVideo("bvid", "BV1aZ1xzbE8z"))

        asyncio.run(run())

    def test_api_client_raises_when_no_match(self):
        async def run():
            client = BilibiliApiClient()

            async def fake_ensure_buvid():
                return None

            async def fake_get_api_json(path, params):
                return {"result": [{"bvid": "BV1xx411c7mD", "title": "无关视频"}]}

            client._ensure_buvid = fake_ensure_buvid
            client._get_api_json = fake_get_api_json
            with self.assertRaises(BilibiliApiError):
                await client.search_video_by_title("“做生意的天才”")

        asyncio.run(run())


class QQCardRuntimeDispatchTests(unittest.TestCase):
    def test_plugin_dispatches_qq_official_card_when_enabled(self):
        from test_main_runtime import FakeEvent, VIEW_DATA, make_plugin
        from bilibili_parser.models import video_from_view_data

        async def run():
            plugin = make_plugin(
                render_mode="text",
                enable_qq_card_title_search=True,
                duplicate_window_seconds=0,
            )
            called_refs = []

            async def fake_resolve(ref):
                called_refs.append(ref)
                return ResolvedVideo("bvid", "BV1aZ1xzbE8z")

            async def fake_fetch(resolved):
                return video_from_view_data(VIEW_DATA)

            plugin._client.resolve_reference = fake_resolve
            plugin._client.fetch_video_info = fake_fetch

            event = FakeEvent(QQ_OFFICIAL_BILI_CARD)
            results = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, called_refs, results

        event, called_refs, results = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(len(called_refs), 1)
        self.assertEqual(called_refs[0].kind, "title_search")
        self.assertEqual(called_refs[0].value, "“做生意的天才”")
        self.assertTrue(any("https://www.bilibili.com/video/" in r for r in results))

    def test_plugin_skips_qq_official_card_when_disabled(self):
        from test_main_runtime import FakeEvent, make_plugin

        async def run():
            plugin = make_plugin(enable_qq_card_title_search=False)
            event = FakeEvent(QQ_OFFICIAL_BILI_CARD)
            results = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, results

        event, results = asyncio.run(run())
        self.assertFalse(event.stopped)
        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
