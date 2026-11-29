import unittest

from bilibili_parser.commands import parse_auth_command, parse_summary_command


class ParseSummaryCommandTests(unittest.TestCase):
    def test_bare_keyword_returns_empty_string_for_usage_hint(self):
        self.assertEqual(parse_summary_command("视频总结", "视频总结"), "")

    def test_parses_target(self):
        self.assertEqual(
            parse_summary_command("视频总结 BV1xx411c7RD", "视频总结"),
            "BV1xx411c7RD",
        )
        self.assertEqual(
            parse_summary_command("视频总结\nhttps://b23.tv/abc", "视频总结"),
            "https://b23.tv/abc",
        )

    def test_ignores_unrelated_or_disabled(self):
        self.assertIsNone(parse_summary_command("随便聊聊", "视频总结"))
        self.assertIsNone(parse_summary_command("视频总结 BV1xx411c7RD", ""))


class ParseAuthCommandTests(unittest.TestCase):
    def test_bare_keyword_and_help(self):
        self.assertEqual(parse_auth_command("B站登录", "B站登录"), "help")
        self.assertEqual(parse_auth_command("B站登录 帮助", "B站登录"), "help")
        self.assertEqual(parse_auth_command("B站登录 help", "B站登录"), "help")

    def test_subcommands(self):
        self.assertEqual(parse_auth_command("B站登录 扫码", "B站登录"), "login")
        self.assertEqual(parse_auth_command("B站登录 login", "B站登录"), "login")
        self.assertEqual(parse_auth_command("B站登录 状态", "B站登录"), "status")
        self.assertEqual(parse_auth_command("B站登录 刷新", "B站登录"), "refresh")
        self.assertEqual(parse_auth_command("B站登录 退出", "B站登录"), "logout")

    def test_casual_chat_is_not_intercepted(self):
        self.assertIsNone(parse_auth_command("B站登录不上了怎么办", "B站登录"))
        self.assertIsNone(parse_auth_command("随便聊聊", "B站登录"))

    def test_empty_keyword_disables_the_command(self):
        self.assertIsNone(parse_auth_command("B站登录 扫码", ""))


if __name__ == "__main__":
    unittest.main()
