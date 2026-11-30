import json
import re
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).parents[1]


class ConfigSchemaTests(unittest.TestCase):
    def test_every_config_key_used_by_main_has_a_schema_entry(self):
        source = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
        used = set(
            re.findall(
                r'(?:_config_int|self\.config\.get)\(\s*"([a-z_]+)"', source
            )
        )
        schema = json.loads(
            (PROJECT_ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        missing = sorted(used - set(schema))
        self.assertEqual(
            missing,
            [],
            f"main.py 使用了但 _conf_schema.json 未声明的配置项：{missing}",
        )

    def test_schema_defaults_match_main_py_defaults(self):
        source = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
        schema = json.loads(
            (PROJECT_ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        for key, entry in schema.items():
            match = re.search(
                rf'_config_int\(\s*"{re.escape(key)}",\s*(-?\d+)', source
            )
            if match:
                self.assertEqual(
                    entry.get("default"),
                    int(match.group(1)),
                    f"{key} 的 schema 默认值与 main.py 不一致",
                )
            bool_match = re.search(
                rf'self\.config\.get\(\s*"{re.escape(key)}",\s*(True|False)\)', source
            )
            if bool_match:
                self.assertEqual(
                    entry.get("default"),
                    bool_match.group(1) == "True",
                    f"{key} 的 schema 默认值与 main.py 不一致",
                )

    def test_schema_excludes_removed_live_and_download_keys(self):
        schema = json.loads(
            (PROJECT_ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        for removed in (
            "enable_live_monitor",
            "live_query_keyword",
            "enable_video_download",
            "enable_audio_download",
            "yaohud_api_key",
            "enable_voice_transcription",
        ):
            self.assertNotIn(removed, schema)

    def test_schema_core_summary_and_auth_keys_exist(self):
        schema = json.loads(
            (PROJECT_ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        required = {
            "max_links_per_message": 3,
            "enable_qq_card_title_search": True,
            "bypass_astrbot_reply": False,
            "send_video_url": False,
            "enable_ai_summary": True,
            "enable_manual_summary": False,
            "manual_summary_keyword": "视频总结",
            "bilibili_auth_keyword": "B站登录",
            "enable_cookie_auto_refresh": True,
            "cookie_refresh_interval_hours": 12,
            "enable_up_monitor": True,
            "up_monitor_keyword": "UP监控",
            "up_monitor_admin_only": False,
            "up_monitor_interval_seconds": 180,
        }
        for key, default in required.items():
            self.assertIn(key, schema, f"缺少配置项 {key}")
            self.assertEqual(schema[key].get("default"), default)


if __name__ == "__main__":
    unittest.main()
