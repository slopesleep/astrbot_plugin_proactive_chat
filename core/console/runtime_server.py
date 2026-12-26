"""通过 AstrBot 的已鉴权插件路由提供管理面板与实时状态。"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from pathlib import Path
from typing import Any

from .api_routes import ApiRoutes
from .state_builder import StateBuilder


def is_running_in_docker() -> bool:
    """检测当前进程是否运行在 Docker / 容器环境中。"""
    if os.path.exists("/.dockerenv"):
        return True

    with suppress(OSError):
        cgroup_path = Path("/proc/self/cgroup")
        if cgroup_path.exists():
            content = cgroup_path.read_text(encoding="utf-8", errors="ignore")
            if "/docker/" in content or "/kubepods/" in content:
                return True

    return os.environ.get("DOCKER_CONTAINER") == "true"


class WebConsoleServer:
    """只注册到宿主，不创建额外的 HTTP 服务。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._listeners: set[asyncio.Event] = set()
        self._handlers = set()
        self.state_builder = StateBuilder(
            plugin, plugin.version, connection_counter=lambda: len(self._listeners)
        )

    async def start(self) -> None:
        routes = ApiRoutes(self.plugin, self.state_builder, is_running_in_docker)
        routes.register(self._handlers, self.events)

    async def stop(self) -> None:
        # AstrBot 4.30 没有 unregister_web_api。只撤销当前实例的回调，
        # 避免旧实例在热重载时移除新实例的同名路由。
        registry = self.plugin.context.registered_web_apis
        registry[:] = [entry for entry in registry if entry[1] not in self._handlers]
        self._handlers.clear()
        for listener in self._listeners:
            listener.set()
        self._listeners.clear()

    async def _broadcast_update(self, reason: str) -> None:
        for listener in self._listeners:
            listener.set()

    async def _broadcast_notification_meta_update(self, reason: str) -> None:
        await self._broadcast_update(reason)

    async def events(self):
        """每个订阅仅保留一个待刷新标记，慢客户端不会积压完整快照。"""
        listener = asyncio.Event()
        self._listeners.add(listener)
        try:
            while listener in self._listeners:
                listener.clear()
                snapshot = await self.state_builder.build_realtime_payload()
                snapshot["sessions"] = self.state_builder.list_known_session_summaries()
                snapshot[
                    "notifications"
                ] = await self.state_builder.build_notification_payload()
                yield f"data: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                while listener in self._listeners:
                    try:
                        await asyncio.wait_for(listener.wait(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    # 合并连续变更，生成快照期间的新事件留到下一轮。
                    await asyncio.sleep(0.3)
                    break
        finally:
            self._listeners.discard(listener)
