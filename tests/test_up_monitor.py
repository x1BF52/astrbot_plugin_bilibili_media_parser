import asyncio
import unittest

from bilibili_parser.api_client import BilibiliApiClient, BilibiliApiError
from bilibili_parser.commands import parse_up_monitor_command, up_uid_from_target
from bilibili_parser.models import video_from_view_data
from bilibili_parser.up_monitor import UpSubscriptionStore, UpVideoBrief


class UpCommandTests(unittest.TestCase):
    def test_up_uid_from_target(self):
        self.assertEqual(up_uid_from_target("946974"), 946974)
        self.assertEqual(up_uid_from_target("UID:946974"), 946974)
        self.assertEqual(up_uid_from_target("uid：946974"), 946974)
        self.assertEqual(
            up_uid_from_target("https://space.bilibili.com/946974/video"), 946974
        )
        self.assertIsNone(up_uid_from_target("0"))
        self.assertIsNone(up_uid_from_target("不是数字"))

    def test_parse_up_monitor_command(self):
        self.assertEqual(parse_up_monitor_command("UP监控", "UP监控"), ("help", None))
        self.assertEqual(
            parse_up_monitor_command("UP监控 订阅 946974", "UP监控"),
            ("subscribe", 946974),
        )
        self.assertEqual(
            parse_up_monitor_command("UP监控 添加 https://space.bilibili.com/946974", "UP监控"),
            ("subscribe", 946974),
        )
        self.assertEqual(
            parse_up_monitor_command("UP监控 取消 946974", "UP监控"),
            ("unsubscribe", 946974),
        )
        self.assertEqual(
            parse_up_monitor_command("UP监控 列表", "UP监控"),
            ("list", None),
        )
        self.assertEqual(
            parse_up_monitor_command("UP监控 清空", "UP监控"),
            ("clear", None),
        )
        self.assertIsNone(parse_up_monitor_command("UP监控怎么用", "UP监控"))
        self.assertIsNone(parse_up_monitor_command("UP监控 订阅 946974", ""))


class UpSubscriptionStoreTests(unittest.TestCase):
    def test_store_round_trip_and_new_video_detection(self):
        store = UpSubscriptionStore()
        initial = [
            UpVideoBrief("BV1old000002", "旧视频2", 200),
            UpVideoBrief("BV1old000001", "旧视频1", 100),
        ]
        changed, _ = store.add(
            946974, "umo:1", up_name="影视飓风", initial_videos=initial
        )
        self.assertTrue(changed)

        # Reload from JSON and verify persistence
        reloaded = UpSubscriptionStore.from_json(store.to_json())
        self.assertEqual(reloaded.up_name(946974), "影视飓风")
        self.assertEqual(reloaded.umos_for(946974), ["umo:1"])

        # Same or older/pinned videos must not trigger notifications
        self.assertEqual(reloaded.detect_new_videos(946974, initial), [])
        self.assertEqual(
            reloaded.detect_new_videos(
                946974,
                [UpVideoBrief("BV1old000000", "置顶更老视频", 50)] + initial,
            ),
            [],
        )

        # Two new videos should be returned oldest-first
        latest = [
            UpVideoBrief("BV1new000002", "新视频2", 400),
            UpVideoBrief("BV1new000001", "新视频1", 300),
            *initial,
        ]
        detected = reloaded.detect_new_videos(946974, latest)
        self.assertEqual(
            [v.bvid for v in detected], ["BV1new000001", "BV1new000002"]
        )

        reloaded.record_videos(946974, latest)
        self.assertEqual(reloaded.detect_new_videos(946974, latest), [])

        removed, _ = reloaded.remove(946974, "umo:1")
        self.assertTrue(removed)
        self.assertEqual(reloaded.uids(), [])


class ApiClientUpVideosTests(unittest.TestCase):
    def test_fetch_up_latest_videos_uses_wbi_arc_search(self):
        async def run():
            client = BilibiliApiClient()
            client._ensure_buvid = lambda: asyncio.sleep(0)
            client._get_wbi_mixin_key = lambda: asyncio.sleep(0, result="ea1db124af3c7062474693fa704f4ff8")

            async def fake_get_api_json(path, params):
                self.assertEqual(path, "/x/space/wbi/arc/search")
                self.assertEqual(params["mid"], "946974")
                self.assertIn("w_rid", params)
                return {
                    "list": {
                        "vlist": [
                            {"bvid": "BV1xx411c7mD", "title": "新视频", "created": 200},
                            {"bvid": "BV1xx411c7mE", "title": "旧视频", "created": 100},
                        ]
                    }
                }

            client._get_api_json = fake_get_api_json
            videos = await client.fetch_up_latest_videos(946974, limit=5)
            await client.close()
            return videos

        videos = asyncio.run(run())
        self.assertEqual(
            [(v.bvid, v.created) for v in videos],
            [("BV1xx411c7mD", 200), ("BV1xx411c7mE", 100)],
        )

    def test_fetch_up_latest_videos_falls_back_to_dynamic_feed(self):
        async def run():
            client = BilibiliApiClient()
            client._ensure_buvid = lambda: asyncio.sleep(0)
            client._get_wbi_mixin_key = lambda: asyncio.sleep(0, result="ea1db124af3c7062474693fa704f4ff8")

            async def fake_get_api_json(path, params):
                if path == "/x/space/wbi/arc/search":
                    raise BilibiliApiError("B 站接口错误 -352：风控校验失败")
                self.assertEqual(path, "/x/polymer/web-dynamic/v1/feed/space")
                return {
                    "items": [
                        {
                            "type": "DYNAMIC_TYPE_AV",
                            "modules": {
                                "module_author": {"pub_ts": 100},
                                "module_dynamic": {
                                    "major": {
                                        "archive": {
                                            "bvid": "BV1xx411c7mE",
                                            "title": "置顶旧视频",
                                        }
                                    }
                                },
                            },
                        },
                        {
                            "type": "DYNAMIC_TYPE_AV",
                            "modules": {
                                "module_author": {"pub_ts": 300},
                                "module_dynamic": {
                                    "major": {
                                        "archive": {
                                            "bvid": "BV1xx411c7mD",
                                            "title": "最新视频",
                                        }
                                    }
                                },
                            },
                        },
                    ]
                }

            client._get_api_json = fake_get_api_json
            videos = await client.fetch_up_latest_videos(946974, limit=5)
            await client.close()
            return videos

        videos = asyncio.run(run())
        self.assertEqual(videos[0].bvid, "BV1xx411c7mD")
        self.assertEqual(videos[0].created, 300)


class UpMonitorRuntimeTests(unittest.TestCase):
    def test_subscribe_poll_summarize_and_send_with_video_url(self):
        from test_main_runtime import FakeEvent, VIEW_DATA, make_plugin

        async def run():
            plugin = make_plugin(
                render_mode="text",
                send_video_url=False,  # Even with global send_video_url=False, UP monitor MUST include the video URL
                enable_up_monitor=True,
                featured_comment_count=0,
            )

            async def fake_up_name(uid: int):
                self.assertEqual(uid, 946974)
                return "影视飓风"

            poll_round = 0

            async def fake_latest_videos(uid: int, *, limit: int = 5):
                if poll_round == 0:
                    return [UpVideoBrief("BV1old000001", "旧视频", 100)]
                return [
                    UpVideoBrief("BV1xx411c7mD", "测试视频标题", 200),
                    UpVideoBrief("BV1old000001", "旧视频", 100),
                ]

            async def fake_fetch_video(_resolved):
                return video_from_view_data(VIEW_DATA)

            async def fake_subtitle(_video, **_kwargs):
                return "这是新视频的字幕内容"

            plugin._client.fetch_up_name = fake_up_name
            plugin._client.fetch_up_latest_videos = fake_latest_videos
            plugin._client.fetch_video_info = fake_fetch_video
            plugin._client.fetch_public_subtitle = fake_subtitle

            # 1. Subscribe via UID command
            sub_event = FakeEvent("UP监控 订阅 946974")
            sub_res = [r async for r in plugin.on_message(sub_event)]
            self.assertTrue(sub_event.stopped)
            self.assertIn("影视飓风", sub_res[0])
            self.assertIn("UID: 946974", sub_res[0])

            # 2. List subscriptions
            list_event = FakeEvent("UP监控 列表")
            list_res = [r async for r in plugin.on_message(list_event)]
            self.assertIn("946974", list_res[0])

            # 3. Simulate poll tick with a newly published video
            poll_round = 1
            await plugin._poll_up_uploads_once()
            self.assertEqual(len(plugin.context.sent), 1)
            umo, chain = plugin.context.sent[0]
            self.assertEqual(umo, sub_event.unified_msg_origin)
            pushed_text = chain[-1].text
            self.assertIn("【UP主更新】", pushed_text)
            self.assertIn("这是模型生成的概要", pushed_text)
            self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD", pushed_text)

            # 4. Subsequent poll with same list must not re-send
            await plugin._poll_up_uploads_once()
            self.assertEqual(len(plugin.context.sent), 1)

            # 5. Unsubscribe
            unsub_event = FakeEvent("UP监控 取消 946974")
            unsub_res = [r async for r in plugin.on_message(unsub_event)]
            self.assertIn("已取消", unsub_res[0])

            await plugin.terminate()

        asyncio.run(run())

    def test_up_monitor_admin_only_blocks_non_admin(self):
        from test_main_runtime import FakeEvent, make_plugin

        async def run():
            plugin = make_plugin(up_monitor_admin_only=True)
            event = FakeEvent("UP监控 订阅 946974")
            res = [r async for r in plugin.on_message(event)]
            await plugin.terminate()
            return event, res

        event, res = asyncio.run(run())
        self.assertTrue(event.stopped)
        self.assertEqual(res, ["仅管理员可操作 UP 主监控命令。"])


if __name__ == "__main__":
    unittest.main()
