import unittest

from bilibili_parser.extractor import (
    extract_video_reference,
    extract_video_references,
    is_non_video_bilibili_url,
)


class DummyJsonComponent:
    def __init__(self, data):
        self.data = data


class ExtractorTests(unittest.TestCase):
    def test_extracts_standard_bvid_url(self):
        result = extract_video_reference(
            "看看 https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333.1007"
        )
        self.assertEqual((result.kind, result.value), ("bvid", "BV1xx411c7mD"))

    def test_extracts_av_number(self):
        result = extract_video_reference("av170001")
        self.assertEqual((result.kind, result.value), ("aid", "170001"))

    def test_extracts_protocol_less_short_link(self):
        result = extract_video_reference("复制这条：b23.tv/AbCd123")
        self.assertEqual(result.kind, "url")
        self.assertEqual(result.value, "https://b23.tv/AbCd123")

    def test_extracts_escaped_qq_mini_program_json(self):
        component = DummyJsonComponent(
            {
                "app": "com.tencent.miniapp_01",
                "meta": {
                    "detail_1": {
                        "qqdocurl": "https:\\/\\/b23.tv\\/AbCd123",
                        "title": "测试视频",
                    }
                },
            }
        )
        result = extract_video_reference("", [component])
        self.assertEqual(result.kind, "url")
        self.assertEqual(result.value, "https://b23.tv/AbCd123")

    def test_extracts_url_encoded_small_program_link(self):
        payload = {
            "prompt": "[哔哩哔哩]",
            "jump": "https%3A%2F%2Fwww.bilibili.com%2Fvideo%2FBV1xx411c7mD",
        }
        result = extract_video_reference("", payload)
        self.assertEqual((result.kind, result.value), ("bvid", "BV1xx411c7mD"))

    def test_extracts_bilibili_video_uri(self):
        result = extract_video_reference("bilibili://video/170001")
        self.assertEqual((result.kind, result.value), ("aid", "170001"))

    def test_ignores_unrelated_url_and_non_video_bilibili_links(self):
        for url in (
            "https://example.com/video/BV123",
            "https://live.bilibili.com/12345",
            "https://www.bilibili.com/read/cv300010",
            "https://www.bilibili.com/opus/967717348014293017",
            "https://www.bilibili.com/audio/au10004684671",
            "https://www.bilibili.com/bangumi/play/ep836366",
            "https://space.bilibili.com/13157457",
            "bilibili://live/12345",
        ):
            with self.subTest(url=url):
                self.assertIsNone(extract_video_reference(url))

    def test_non_video_url_detector(self):
        self.assertTrue(is_non_video_bilibili_url("https://live.bilibili.com/12345"))
        self.assertTrue(is_non_video_bilibili_url("https://www.bilibili.com/opus/123"))
        self.assertTrue(is_non_video_bilibili_url("https://space.bilibili.com/123"))
        self.assertFalse(
            is_non_video_bilibili_url("https://www.bilibili.com/video/BV1xx411c7mD")
        )

    def test_extracts_part_selector_from_video_url(self):
        cases = {
            "https://www.bilibili.com/video/BV1xx411c7mD?p=3": 3,
            "https://www.bilibili.com/video/BV1xx411c7mD": 1,
            "https://www.bilibili.com/video/av170001?p=2": 2,
        }
        for text, expected_page in cases.items():
            with self.subTest(text=text):
                result = extract_video_reference(text)
                self.assertEqual(result.page, expected_page)

    def test_part_selector_does_not_leak_across_links(self):
        references = extract_video_references(
            "https://www.bilibili.com/video/BV1xx411c7mD "
            "https://www.bilibili.com/video/BV1xx411c7mE?p=4"
        )
        self.assertEqual(references[0].page, 1)
        self.assertEqual(references[1].page, 4)

    def test_extracts_video_from_space_url_with_bvid(self):
        result = extract_video_reference(
            "https://space.bilibili.com/13157457/video/BV1xx411c7mD"
        )
        self.assertEqual((result.kind, result.value), ("bvid", "BV1xx411c7mD"))


class MultiReferenceExtractionTests(unittest.TestCase):
    def test_extracts_multiple_video_links_in_order(self):
        references = extract_video_references(
            "看这个 https://www.bilibili.com/video/BV1xx411c7mD "
            "还有直播 https://live.bilibili.com/12345 "
            "以及 av170001"
        )
        self.assertEqual(
            [(r.kind, r.value) for r in references],
            [
                ("bvid", "BV1xx411c7mD"),
                ("aid", "170001"),
            ],
        )

    def test_deduplicates_repeated_links(self):
        references = extract_video_references(
            "BV1xx411c7mD 和 https://www.bilibili.com/video/BV1xx411c7mD"
        )
        self.assertEqual(len(references), 1)
        self.assertEqual(references[0].kind, "bvid")

    def test_ignores_non_bilibili_urls(self):
        references = extract_video_references(
            "看看 https://example.com/a 和 https://b23.tv/x"
        )
        self.assertEqual(
            [(r.kind, r.value) for r in references],
            [("url", "https://b23.tv/x")],
        )


if __name__ == "__main__":
    unittest.main()
