"""Run with unittest discovery in an AstrBot 4.30 environment."""

import asyncio
import json
import sys
import unittest
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from astrbot.api.web import bind_request_context
from astrbot.core.star.context import Context
from astrbot.core.star.star_manager import PluginManager
from astrbot.dashboard.services.plugin_page_service import PluginPageService

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
WebConsoleServer = import_module(f"{ROOT.name}.core.console").WebConsoleServer


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ctx = Context.__new__(Context)
        self.ctx.registered_web_apis = []
        self.plugin = SimpleNamespace(
            config={"web_admin": {"enabled": True, "password": "legacy"}},
            context=self.ctx,
            version="test",
        )
        self.panel = WebConsoleServer(self.plugin)
        await self.panel.start()
        self.addAsyncCleanup(self.panel.stop)

    async def test_dashboard_entry(self):
        meta = PluginManager._load_plugin_metadata(str(ROOT))
        meta.root_dir_name = ROOT.name
        service = PluginPageService(SimpleNamespace(plugin_store_path=str(ROOT.parent)))
        views = await service.serialize_plugin_pages(meta)
        self.assertEqual([v["title"] for v in views], ["主动消息"])
        self.assertEqual(meta.views[0].icon, "logo.png")
        page = ROOT / "pages" / views[0]["name"]
        for name in ["index.html", "panel.js", "vendor.js", "panel.css", "mermaid.js"]:
            self.assertTrue((page / name).is_file(), name)
        self.assertEqual(
            (ROOT / "logo.png").read_bytes(), (page / "logo.png").read_bytes()
        )

    async def test_config_ignores_legacy_login_and_port(self):
        routes = {
            (path, methods[0]): fn
            for path, fn, methods, _ in self.ctx.registered_web_apis
        }
        prefix = "/astrbot_plugin_proactive_chat/"
        with bind_request_context(SimpleNamespace(query={})):
            config = await routes[prefix + "config", "GET"]()
            self.assertNotIn("web_admin", config)
            self.assertNotIn(
                "web_admin", await routes[prefix + "config-schema", "GET"]()
            )
        with bind_request_context(SimpleNamespace(content_type="text/plain")):
            result = await routes[prefix + "jobs/trigger", "POST"]()
            self.assertEqual(result["status"], "error")
        self.assertNotIn((prefix + "login", "POST"), routes)
        self.assertIn((prefix + "jobs/cancel", "POST"), routes)
        self.assertIn((prefix + "events", "GET"), routes)

    async def test_reload_preserves_new_handlers(self):
        count = len(self.ctx.registered_web_apis)
        new = WebConsoleServer(self.plugin)
        await new.start()
        await self.panel.stop()
        self.assertEqual(len(self.ctx.registered_web_apis), count)
        await new.stop()
        self.assertFalse(self.ctx.registered_web_apis)

    async def test_stream_updates_and_shutdown(self):
        self.panel.state_builder = SimpleNamespace(
            build_realtime_payload=AsyncMock(side_effect=[{"jobs": []}, {"jobs": [1]}]),
            list_known_session_summaries=Mock(return_value=[]),
            build_notification_payload=AsyncMock(return_value={}),
        )
        stream = self.panel.events()
        first = await anext(stream)
        self.assertEqual(json.loads(first.removeprefix("data: "))["jobs"], [])
        await self.panel._broadcast_update("jobs")
        second = await asyncio.wait_for(anext(stream), 2)
        self.assertEqual(json.loads(second.removeprefix("data: "))["jobs"], [1])
        await self.panel.stop()
        with self.assertRaises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), 1)
