import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_proactive_chat.core.services import llm_service  # noqa: E402
from astrbot_plugin_proactive_chat.utils import time_utils  # noqa: E402


class TimerTimeTests(unittest.IsolatedAsyncioTestCase):
    def test_local_clock(self):
        zone = ZoneInfo("Asia/Shanghai")
        for hour, label in [
            (0, "凌晨"),
            (3, "凌晨"),
            (9, "上午"),
            (12, "中午"),
            (15, "下午"),
            (23, "晚上"),
        ]:
            with self.subTest(hour=hour), patch.object(time_utils, "datetime") as clock:
                clock.now.return_value = datetime(2026, 12, 27, hour, 32, tzinfo=zone)
                self.assertEqual(
                    time_utils.format_current_time(zone),
                    f"2026年12月27日 周日 {label} {hour:02d}:32",
                )
                clock.now.assert_called_once_with(zone)

    async def test_prepared_and_legacy_templates_get_one_clock_only_in_system_prompt(
        self,
    ):
        plugin = SimpleNamespace(
            timezone=ZoneInfo("Asia/Shanghai"),
            context_service=SimpleNamespace(sanitize_history_content=list),
            telemetry=None,
        )
        service = llm_service.LlmService(plugin)
        service.resolve_chat_provider = AsyncMock(return_value=object())
        now = "2026年12月27日 周日 凌晨 03:32"
        for prepared in ("无新消息，自然聊一句。", f"现在是{now}", None):
            with (
                self.subTest(prepared=prepared),
                patch.object(llm_service, "format_current_time", return_value=now),
                patch.object(
                    llm_service, "invoke_provider", new_callable=AsyncMock
                ) as send,
            ):
                send.return_value = SimpleNamespace(completion_text="晚安")
                await service.generate_llm_response(
                    "test",
                    {"proactive_prompt": "现在是{{current_time}}"},
                    [],
                    "原有人格",
                    0,
                    prepared_prompt=prepared,
                    extra_parts=[] if prepared else None,
                )
                req = send.await_args.args[1]
                self.assertEqual(req.system_prompt.count(now), 1)
                self.assertIn("原有人格", req.system_prompt)
                self.assertNotIn("{{current_time}}", req.system_prompt)
                self.assertEqual(req.prompt, "<timer/>")
                self.assertEqual(req.contexts, [])
                self.assertFalse(req.extra_user_content_parts)
