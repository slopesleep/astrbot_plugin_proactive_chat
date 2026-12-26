"""主动消息扩展面板接口。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.web import request, stream_response
from starlette.background import BackgroundTasks
from starlette.responses import JSONResponse

from ..domain.domain_enums import TriggerSource


def _error(payload: dict, status_code: int):
    # Bridge 只转交响应中的 data，保留业务错误码供前端区分重复操作。
    return {"data": {"error_code": status_code, **payload}}


class ApiRoutes:
    """注册在 AstrBot 插件名下，由 Dashboard 校验登录和插件权限。"""

    def __init__(self, plugin: Any, state_builder: Any, is_docker_fn) -> None:
        self.plugin = plugin
        self.state_builder = state_builder
        self.config = plugin.config
        self._is_running_in_docker = is_docker_fn

    def _sync_telemetry_config(self) -> None:
        """把内存中的最新配置同步给遥测管理器。

        TelemetryManager 在实例化时缓存了 enabled 开关，配置保存后不同步的话，
        Web 面板里关闭遥测会看起来成功但事件仍在继续上报。
        """
        telemetry = getattr(self.plugin, "telemetry", None)
        apply_config = getattr(telemetry, "apply_config", None)
        if not callable(apply_config):
            return
        try:
            apply_config(dict(self.config))
        except Exception as e:
            logger.debug(f"[主动消息] 同步遥测开关失败喵: {e}")

    def register(self, handlers: set, events) -> None:
        plugin = self.plugin
        state = self.state_builder

        def route(method, endpoint, *fields, payload=False):
            # 会话标识和文件名可能含斜线、问号等，统一走查询参数或 JSON。
            def register_handler(handler):
                async def invoke():
                    if method == "POST":
                        # 限定 JSON，拒绝跨站表单等简单请求。
                        content_type = (request.content_type or "").split(";", 1)[0]
                        if content_type.strip().lower() != "application/json":
                            return {"status": "error", "message": "请使用 JSON 提交"}
                        params = await request.json()
                        if not isinstance(params, dict):
                            return {
                                "status": "error",
                                "message": "请求体必须是 JSON 对象",
                            }
                    else:
                        params = request.query
                    args = {}
                    for field in fields:
                        value = params.get(field, "")
                        if not isinstance(value, str) or (
                            field != "timer_kind" and not value.strip()
                        ):
                            return {"status": "error", "message": f"参数无效：{field}"}
                        args[field] = value
                    if payload:
                        args["payload"] = params
                    return await handler(**args)

                plugin.context.register_web_api(
                    f"/astrbot_plugin_proactive_chat/{endpoint}",
                    invoke,
                    [method],
                    f"主动消息 · {endpoint}",
                )
                handlers.add(invoke)
                return handler

            return register_handler

        @route("GET", "events")
        async def subscribe():
            return stream_response(
                events(),
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        async def _broadcast_web_update(reason: str) -> None:
            """向 Web 控制台广播全量刷新（不可用时静默跳过）。"""
            web = getattr(plugin, "web_admin_server", None)
            if web:
                await web._broadcast_update(reason)

        # 运行状态总览（含计时器卡片与连接数）。
        @route("GET", "status")
        async def get_status():
            return await state.build_status_payload()

        # 可浏览的 Markdown 文档列表。
        @route("GET", "markdown-files")
        async def list_markdown_files():
            return {"items": state.list_markdown_documents()}

        # 读取单个 Markdown 文档内容（仅允许白名单目录）。
        @route("GET", "markdown-files/content", "file_path")
        async def get_markdown_file(file_path: str):
            resolved = state.resolve_markdown_document(file_path)
            if not resolved:
                return _error({"error": "文档不存在或不允许访问"}, status_code=404)

            try:
                content = await asyncio.to_thread(resolved.read_text, encoding="utf-8")
            except UnicodeDecodeError:
                return _error(
                    {"error": "文档编码不受支持，仅支持 UTF-8 Markdown 文件"},
                    status_code=400,
                )
            except Exception as e:
                logger.error(f"[主动消息] 读取 Markdown 文档失败喵: {e}")
                return _error(
                    {"error": "读取文档失败", "message": str(e)}, status_code=500
                )

            return {
                "path": state.to_workspace_relative_path(resolved),
                "title": resolved.stem,
                "content": content,
                "content_format": "markdown",
            }

        def _config_group(key: str) -> dict[str, Any]:
            """读取配置分组并保证返回对象，避免历史脏数据（如 null）让配置页整体不可用。"""
            value = self.config.get(key)
            return dict(value) if isinstance(value, dict) else {}

        @route("GET", "config")
        async def get_config():
            # admin_users 是顶层列表而非分组，单独处理：它是管理指令的权限边界，
            # 必须在 WebUI 可读可写，否则用户无法在面板里授予插件管理员。
            admin_users = self.config.get("admin_users") or []
            if not isinstance(admin_users, list):
                admin_users = []
            # 返回所有可编辑分组，保证前端渲染的字段与服务端保存范围一致。
            return {
                "admin_users": [str(item) for item in admin_users],
                "friend_settings": _config_group("friend_settings"),
                "group_settings": _config_group("group_settings"),
                "notification_settings": _config_group("notification_settings"),
                "telemetry_config": _config_group("telemetry_config"),
            }

        # 可用人格列表：直接读 AstrBot 的 persona_manager，与 WebUI 保持同源。
        @route("GET", "personas")
        async def list_personas():
            personas = await plugin.context_service.list_available_personas()
            return {
                "personas": personas,
                # 供前端在 select_persona 控件中渲染“继承/不使用”两个特殊选项。
                "special_options": [
                    {"value": "", "label": "跟随 AstrBot 当前人格"},
                    {
                        "value": "[%None]",
                        "label": "不使用人格（仅用主动消息提示词）",
                    },
                ],
            }

        # 返回配置 schema，供前端渲染配置表单。
        # 优先使用运行期装配结果：已合并各 Feature 的配置声明，
        # 比磁盘上的静态文件更贴近当前实际生效的配置结构。
        @route("GET", "config-schema")
        async def get_config_schema():
            runtime_schema = getattr(self.config, "schema", None)
            if isinstance(runtime_schema, dict) and runtime_schema:
                return {k: v for k, v in runtime_schema.items() if k != "web_admin"}

            schema_path = Path(__file__).resolve().parents[2] / "_conf_schema.json"
            if schema_path.exists():
                try:
                    schema_text = await asyncio.to_thread(
                        schema_path.read_text, encoding="utf-8"
                    )
                    return json.loads(schema_text)
                except Exception as e:
                    logger.error(f"[主动消息] 读取 Schema 失败喵: {e}")
            return {}

        # 更新配置：接受 Schema 中全部可编辑分组，避免前端保存后字段被静默丢弃。
        @route("POST", "config", payload=True)
        async def update_config(payload: dict[str, Any]):
            allowed_keys = {
                "friend_settings",
                "group_settings",
                "notification_settings",
                "telemetry_config",
            }
            # 分组必须是对象：若写入 null，后续 GET /api/config 的 dict(...) 会抛错，
            # 配置编辑器将无法重新加载，只能手动改配置文件才能恢复。
            invalid_keys = [
                key
                for key in sorted(allowed_keys)
                if key in payload and not isinstance(payload[key], dict)
            ]
            if invalid_keys:
                return _error(
                    {
                        "error": "配置分组必须是对象",
                        "invalid_keys": invalid_keys,
                    },
                    status_code=400,
                )

            # admin_users 是顶层列表，单独校验并去空白，避免空串混入权限名单。
            admin_users_payload = None
            if "admin_users" in payload:
                raw_admins = payload.get("admin_users")
                if raw_admins is None:
                    raw_admins = []
                if not isinstance(raw_admins, list):
                    return _error(
                        {
                            "error": "admin_users 必须是字符串数组",
                            "invalid_keys": ["admin_users"],
                        },
                        status_code=400,
                    )
                if any(not isinstance(item, str) for item in raw_admins):
                    return _error(
                        {
                            "error": "admin_users 必须是字符串数组",
                            "invalid_keys": ["admin_users"],
                        },
                        status_code=400,
                    )
                admin_users_payload = [
                    item.strip() for item in raw_admins if item.strip()
                ]

            # 遥测开关必须是布尔值。
            telemetry_payload = payload.get("telemetry_config")
            if isinstance(telemetry_payload, dict) and "enabled" in telemetry_payload:
                if not isinstance(telemetry_payload["enabled"], bool):
                    return _error(
                        {
                            "error": "telemetry_config.enabled 必须是布尔值",
                            "invalid_keys": ["telemetry_config.enabled"],
                        },
                        status_code=400,
                    )

            for key in allowed_keys:
                if key not in payload:
                    continue
                self.config[key] = payload[key]

            if admin_users_payload is not None:
                self.config["admin_users"] = admin_users_payload

            # 遥测开关是运行期缓存的，必须在内存配置更新后同步，否则要重启才生效。
            self._sync_telemetry_config()
            # 配置可能改了人格，清掉人格摘要缓存，避免面板短时间仍显示旧值。
            invalidate = getattr(state, "invalidate_persona_cache", None)
            if callable(invalidate):
                invalidate()

            try:
                plugin.config.save_config()
            except Exception as e:
                # 内存已更新但落盘失败：仍广播以保持前端与内存一致，并明确报错。
                logger.error(f"[主动消息] 保存配置失败喵: {e}")
                await _broadcast_web_update("config")
                return _error(
                    {
                        "ok": False,
                        "error": "配置已应用到内存，但保存到磁盘失败",
                        "message": str(e),
                    },
                    status_code=500,
                )

            await _broadcast_web_update("config")
            return {"ok": True}

        # 会话差异配置：列出已知会话及其生效状态。
        @route("GET", "session-config/sessions")
        async def list_session_configs():
            sessions = state.list_known_sessions()
            result = []
            for session in sessions:
                override = plugin.session_override_manager.get_override(session)
                effective = plugin.config_service.get_session_config(session)
                session_name = plugin.session_service.get_session_name(
                    session, effective
                )
                result.append(
                    {
                        "session": session,
                        "session_name": session_name,
                        "session_display_name": plugin.session_service.get_session_display_name(
                            session, effective
                        ),
                        "has_override": bool(override),
                        "override_keys": list(override.keys()),
                        "enabled": bool(effective and effective.get("enable", False)),
                        "next_trigger_time": plugin.session_data.get(session, {}).get(
                            "next_trigger_time"
                        ),
                        "unanswered_count": plugin.session_data.get(session, {}).get(
                            "unanswered_count", 0
                        ),
                    }
                )
            return {"sessions": result}

        # 读取单个会话的 base/override/effective 三层配置。
        @route("GET", "session-config", "umo")
        async def get_session_config(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            base = plugin.config_service.get_base_session_config(normalized)
            return {
                "session": normalized,
                "base": base,
                "override": plugin.session_override_manager.get_override(normalized),
                "effective": plugin.config_service.get_session_config(normalized),
            }

        # 预览某会话最终生效的人格与来源，使用独立前缀避免路径贪婪匹配。
        @route("GET", "persona-preview", "umo")
        async def preview_session_persona(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            # 解析对话人格需要真实对话对象，缺失时按 None 处理即可。
            conversation = None
            try:
                conv_id = (
                    await plugin.context.conversation_manager.get_curr_conversation_id(
                        normalized
                    )
                )
                if conv_id:
                    conversation = (
                        await plugin.context.conversation_manager.get_conversation(
                            normalized, conv_id
                        )
                    )
            except Exception as e:
                logger.debug(f"[主动消息] 预览人格时读取对话失败喵: {e}")

            service = plugin.context_service
            # 预览属于调试路径，高频调用不应反复刷人格遮蔽日志。
            resolution = await service.resolve_persona(
                normalized, conversation, log_shadow=False
            )
            # 各来源原始取值一并返回，便于定位优先级遮蔽问题。
            candidates = {
                "plugin_config": service.get_plugin_persona_id(normalized),
                "profile": service.get_profile_persona_id(normalized),
                "session_rule": await service.get_session_rule_persona_id(normalized),
                "conversation": service.get_conversation_persona_id(conversation),
                "default": await service.get_default_persona_id(normalized),
            }
            return {
                "session": normalized,
                "persona_id": resolution.persona_id,
                "persona_name": resolution.persona_name,
                "persona_source": resolution.source,
                "persona_source_label": resolution.source_label,
                "has_prompt": bool(resolution.system_prompt),
                "disabled": resolution.disabled,
                "candidates": candidates,
            }

        # 写入会话配置：mode=override 直接覆盖差异；否则按 effective 反推差异。
        @route("POST", "session-config", "umo", payload=True)
        async def update_session_config(umo: str, payload: dict[str, Any]):
            normalized = plugin.session_service.normalize_session_id(umo)
            mode = payload.get("mode", "effective")

            saved = True
            if mode == "override":
                override = payload.get("override", {})
                if not isinstance(override, dict):
                    return _error({"error": "override 必须是对象"}, status_code=400)
                saved = await plugin.session_override_manager.set_override(
                    normalized, override
                )
            else:
                effective = payload.get("effective", {})
                if not isinstance(effective, dict):
                    return _error({"error": "effective 必须是对象"}, status_code=400)
                base = plugin.config_service.get_base_session_config(normalized)
                if not base:
                    return _error(
                        {
                            "error": "会话未命中 friend/group 全局配置，无法保存 effective"
                        },
                        status_code=400,
                    )
                saved = (
                    await plugin.session_override_manager.update_session_from_effective(
                        normalized, base, effective
                    )
                )

            # 会话 override 可能包含 persona_id，必须在广播前失效该会话的
            # 人格缓存，否则状态卡片与任务列表会继续显示旧人格。
            invalidate = getattr(state, "invalidate_persona_cache", None)
            if callable(invalidate):
                invalidate(normalized)
            await _broadcast_web_update("session-config")
            if not saved:
                # 与 /api/config 保持一致：内存已改但磁盘没写成功，必须显式报错。
                return _error(
                    {
                        "ok": False,
                        "session": normalized,
                        "error": "会话配置已应用到内存，但保存到磁盘失败",
                    },
                    status_code=500,
                )
            return {
                "ok": True,
                "session": normalized,
                "override": plugin.session_override_manager.get_override(normalized),
                "effective": plugin.config_service.get_session_config(normalized),
            }

        # 删除会话差异配置，恢复到全局配置。
        @route("POST", "session-config/reset", "umo")
        async def reset_session_config(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            saved = await plugin.session_override_manager.delete_override(normalized)
            # 删除覆写同样会改变生效人格，需与写入路径一致地失效缓存。
            invalidate = getattr(state, "invalidate_persona_cache", None)
            if callable(invalidate):
                invalidate(normalized)
            await _broadcast_web_update("session-config")
            if not saved:
                return _error(
                    {
                        "ok": False,
                        "session": normalized,
                        "error": "会话配置已从内存移除，但保存到磁盘失败",
                    },
                    status_code=500,
                )
            return {
                "ok": True,
                "session": normalized,
                "override": {},
                "effective": plugin.config_service.get_session_config(normalized),
            }

        # 调度任务列表。
        @route("GET", "jobs")
        async def list_jobs():
            return {"jobs": await state.collect_jobs_async()}

        # 手动重新调度下一次主动消息（不重置未回复计数）。
        @route("POST", "jobs/reschedule", "umo")
        async def reschedule_job(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            session_config = plugin.config_service.get_session_config(normalized)
            if not session_config or not session_config.get("enable", False):
                return _error(
                    {
                        "ok": False,
                        "session": normalized,
                        "error": "会话未启用或配置不存在，无法重新调度",
                    },
                    status_code=400,
                )

            await plugin.scheduler_service.schedule_next_chat_and_save(
                normalized, reset_counter=False
            )
            await _broadcast_web_update("jobs")
            return {
                "ok": True,
                "session": normalized,
                "message": "已重新调度下一次主动消息时间",
            }

        # 通知列表（含未读标记）。
        @route("GET", "notifications")
        async def get_notifications():
            return await state.build_notification_payload()

        # 标记单条通知为已读。
        @route("POST", "notifications/read", payload=True)
        async def mark_notification_read(payload: dict[str, Any]):
            if not getattr(plugin, "notification_center", None):
                return _error({"error": "通知系统不可用"}, status_code=503)

            notification_id = payload.get("id")
            if notification_id is None:
                return _error({"error": "缺少必填字段 id"}, status_code=400)
            try:
                normalized_id = int(notification_id)
            except (TypeError, ValueError):
                return _error({"error": "id 必须是数字"}, status_code=400)

            result = await plugin.notification_center.mark_as_read(normalized_id)
            await _broadcast_web_update("notifications")
            return result

        # 全部标记为已读。
        @route("POST", "notifications/read-all")
        async def mark_all_notifications_read():
            if not getattr(plugin, "notification_center", None):
                return _error({"error": "通知系统不可用"}, status_code=503)
            result = await plugin.notification_center.mark_all_as_read()
            await _broadcast_web_update("notifications")
            return result

        # 立即拉取远端通知。
        @route("POST", "notifications/refresh")
        async def refresh_notifications():
            if not getattr(plugin, "notification_center", None):
                return _error({"error": "通知系统不可用"}, status_code=503)
            changed = await plugin.notification_center.refresh()
            await _broadcast_web_update("notifications")
            payload = await plugin.notification_center.get_payload()
            return {
                "ok": True,
                "changed": changed,
                "items": payload.get("items", []),
                "meta": payload.get("meta", {}),
            }

        # 在宿主机文件管理器中打开插件目录或数据目录。
        @route("POST", "open-directory", payload=True)
        async def open_directory(payload: dict[str, Any]):
            target = str(payload.get("path", "plugin")).strip().lower()
            if target == "data":
                # path=data 时打开插件的数据目录。
                directory = Path(plugin.data_dir)
            else:
                # 默认打开插件代码目录（console 上溯两级）。
                directory = Path(__file__).resolve().parents[2]

            try:
                directory.mkdir(parents=True, exist_ok=True)
                dir_str = str(directory)

                if self._is_running_in_docker():
                    return _error(
                        {
                            "error": "Docker 环境下不支持在宿主机直接打开目录，请手动查看挂载路径",
                            "path": dir_str,
                        },
                        status_code=400,
                    )

                if os.name == "nt":
                    await asyncio.to_thread(os.startfile, dir_str)
                elif sys.platform == "darwin":
                    result = await asyncio.to_thread(
                        subprocess.run,
                        ["open", dir_str],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or "未知错误").strip()
                        return _error(
                            {
                                "error": "打开目录失败（macOS）",
                                "message": f"open 命令执行失败: {detail}",
                                "path": dir_str,
                            },
                            status_code=500,
                        )
                else:
                    result = await asyncio.to_thread(
                        subprocess.run,
                        ["xdg-open", dir_str],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or "未知错误").strip()
                        return _error(
                            {
                                "error": "打开目录失败（Linux）",
                                "message": (
                                    "xdg-open 执行失败，服务器可能缺少桌面环境或未安装 xdg-open: "
                                    f"{detail}"
                                ),
                                "path": dir_str,
                            },
                            status_code=500,
                        )

                return {
                    "ok": True,
                    "path": dir_str,
                    "message": "已在系统文件管理器中打开目录",
                }
            except FileNotFoundError as e:
                logger.error(f"[主动消息] 打开目录失败（命令缺失）喵: {e}")
                return _error(
                    {
                        "error": "打开目录失败：系统缺少所需命令",
                        "message": "请确认系统已安装对应文件管理器命令（如 open / xdg-open）",
                        "path": str(directory),
                    },
                    status_code=500,
                )
            except PermissionError as e:
                logger.error(f"[主动消息] 打开目录失败（权限不足）喵: {e}")
                return _error(
                    {
                        "error": "打开目录失败：权限不足",
                        "message": str(e),
                        "path": str(directory),
                    },
                    status_code=500,
                )
            except Exception as e:
                logger.error(f"[主动消息] 打开目录失败喵: {e}")
                return _error(
                    {
                        "error": "打开目录失败",
                        "message": str(e),
                        "path": str(directory),
                    },
                    status_code=500,
                )

        # ------------------------------------------------------------------
        # 运维快捷操作（等价于 /主动消息重启 与 /重启AstrBot 指令）
        # ------------------------------------------------------------------
        @route("POST", "plugin/reload")
        async def reload_plugin():
            background_tasks = BackgroundTasks()
            service = getattr(plugin, "command_service", None)
            if service is None:
                return _error({"error": "指令服务未就绪"}, status_code=503)

            try:
                message = service.register_reload_task(background_tasks)
            except Exception as e:
                logger.error(f"[主动消息] Web 端重载插件失败喵: {e}")
                return _error(
                    {"error": "重载插件失败", "message": str(e)}, status_code=500
                )

            return JSONResponse(
                {"ok": True, "message": message}, background=background_tasks
            )

        @route("POST", "astrbot/restart")
        async def restart_astrbot():
            service = getattr(plugin, "command_service", None)
            if service is None:
                return _error({"error": "指令服务未就绪"}, status_code=503)

            try:
                ok, message, status_code = await service.web_restart_astrbot()
            except Exception as e:
                logger.error(f"[主动消息] Web 端重启 AstrBot 失败喵: {e}")
                return _error(
                    {"error": "重启 AstrBot 失败", "message": str(e)}, status_code=500
                )

            if not ok:
                # 409 表示已有重启任务在跑（幂等跳过），不是真的失败。
                return _error(
                    {"ok": False, "error": message, "in_progress": status_code == 409},
                    status_code=status_code,
                )
            return {"ok": True, "message": message}

        # 立即触发一次主动消息（异步执行，占用期间拒绝重复触发）。
        @route("POST", "jobs/trigger", "umo")
        async def trigger_job(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            if normalized in plugin.manual_trigger_sessions:
                return _error(
                    {
                        "ok": False,
                        "session": normalized,
                        "in_progress": True,
                        "message": "该任务正在立即触发中，请等待当前执行完成",
                    },
                    status_code=409,
                )

            plugin.manual_trigger_sessions.add(normalized)
            # 纳入统一任务登记，插件终止时可被一并取消，避免游离后台任务。
            plugin._track_task(
                asyncio.create_task(
                    plugin.check_and_chat(normalized, trigger=TriggerSource.MANUAL)
                )
            )
            await _broadcast_web_update("jobs")
            return {
                "ok": True,
                "session": normalized,
                "in_progress": True,
                "message": "已开始立即触发，正在等待 LLM 完成回复",
            }

        # 取消会话已注册的调度任务，并清除其持久化的触发时间。
        @route("POST", "jobs/cancel", "umo")
        async def cancel_job(umo: str):
            normalized = plugin.session_service.normalize_session_id(umo)
            removed = False
            try:
                plugin.scheduler.remove_job(normalized)
                removed = True
            except Exception:
                pass

            async with plugin.data_lock:
                if normalized in plugin.session_data:
                    plugin.session_data[normalized].pop("next_trigger_time", None)
                    await plugin.storage_service.save_data()

            if removed:
                logger.info(
                    f"[主动消息] Web 管理端已取消 {plugin.session_service.get_session_log_str(normalized)} 的调度任务喵。"
                )
            else:
                logger.warning(
                    f"[主动消息] Web 管理端请求取消 {plugin.session_service.get_session_log_str(normalized)} 的调度任务喵，但当前未找到可取消任务。"
                )

            await _broadcast_web_update("jobs")
            return {"ok": True, "session": normalized, "removed": removed}

        # 结束会话当前的计时器：只退场并登记下一次任务，不会真正发送主动消息。
        @route("POST", "timers/finish", "umo", "timer_kind")
        async def finish_timer(umo: str, timer_kind: str = ""):
            normalized = plugin.session_service.normalize_session_id(umo)
            result = await plugin.scheduler_service.finish_timer(normalized, timer_kind)
            await _broadcast_web_update("timers")
            if not result.get("ok"):
                if result.get("reason") == "reschedule_failed":
                    return _error(
                        {
                            "ok": False,
                            "session": normalized,
                            "error": "登记后续任务失败，原计时器已保留",
                        },
                        status_code=500,
                    )
                return _error(
                    {
                        "ok": False,
                        "session": normalized,
                        "error": "该会话当前没有正在运行的计时器",
                    },
                    status_code=404,
                )
            return {
                "ok": True,
                "session": normalized,
                "scheduled": bool(result.get("scheduled")),
                "message": "已结束计时器，下一次主动消息已进入任务管理页",
            }

        # 按当前配置重新开始计时，不发送消息也不改动未回复计数。
        @route("POST", "timers/reset", "umo", "timer_kind")
        async def reset_timer(umo: str, timer_kind: str = ""):
            normalized = plugin.session_service.normalize_session_id(umo)
            result = await plugin.scheduler_service.reset_timer(normalized, timer_kind)
            await _broadcast_web_update("timers")
            if not result.get("ok"):
                reason = result.get("reason")
                if reason == "disabled":
                    error = "会话未启用或不存在，无法重置计时器"
                elif reason == "already_scheduled":
                    error = "该会话已有待发送任务，无需重新计时"
                elif reason == "max_unanswered":
                    error = "未回复次数已达上限，不会重新计时"
                else:
                    error = "该会话没有可重置的计时器配置"
                return _error(
                    {"ok": False, "session": normalized, "error": error},
                    status_code=400,
                )
            return {
                "ok": True,
                "session": normalized,
                "message": "已按当前配置重新开始计时",
            }
