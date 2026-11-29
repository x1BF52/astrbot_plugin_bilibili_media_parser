import ast
import unittest
from pathlib import Path


class MainHandlerContractTests(unittest.TestCase):
    def test_event_is_stopped_only_after_all_yielded_results(self):
        source_path = Path(__file__).parents[1] / "main.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        handler = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_message"
        )
        yield_lines = [
            node.lineno for node in ast.walk(handler) if isinstance(node, ast.Yield)
        ]
        stop_lines = [
            node.lineno
            for node in ast.walk(handler)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "stop_event"
        ]

        self.assertTrue(yield_lines)
        self.assertEqual(len(stop_lines), 1)
        self.assertGreater(stop_lines[0], max(yield_lines))

    def test_handler_sends_the_canonical_bilibili_link(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertIn("B站视频源链接：", source)
        self.assertIn("video.canonical_url", source)
        self.assertIn("Comp.Image.fromFileSystem(image_path)", source)
        self.assertIn("Comp.Plain", source)

    def test_event_is_stopped_only_when_the_message_was_handled(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertIn("handled = False", source)
        self.assertIn("if not references:\n                return", source)
        self.assertIn("if handled:", source)
        self.assertLess(
            source.index("if handled:"), source.index("event.stop_event()")
        )

    def test_multi_link_dispatch_is_bounded(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertIn("extract_video_references(", source)
        self.assertIn('"max_links_per_message", 3, 1, 5', source)
        self.assertIn("for reference in references[:limit]:", source)

    def test_live_and_download_features_are_removed(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        for forbidden in (
            "live_monitor",
            "yaohud",
            "faster_whisper",
            "_handle_download_request",
            "_live_monitor_loop",
            "Comp.Video.fromBase64",
            "Comp.Record.fromBase64",
        ):
            self.assertNotIn(forbidden, source)

    def test_summary_and_comments_run_concurrently(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertIn("self._with_optional_summary(event, video)", source)
        self.assertIn("self._with_featured_comments(video)", source)
        self.assertIn("asyncio.gather(", source)

    def test_short_link_and_wbi_subtitles_are_wired(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        client_source = (
            Path(__file__).parents[1] / "bilibili_parser" / "api_client.py"
        ).read_text(encoding="utf-8")
        self.assertIn("def _embedded_reference", client_source)
        self.assertIn("/x/player/wbi/v2", client_source)
        self.assertIn("AsyncTTLCache", source)
        self.assertIn("NonVideoBilibiliError", source)


if __name__ == "__main__":
    unittest.main()
