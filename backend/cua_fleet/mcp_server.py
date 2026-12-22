"""Streamable-HTTP Fleet MCP server for on-device agents (Mac, Windows, Linux).

Exposes:
- `delegate_computer_task`: delegates a goal to the configured LLM orchestrator to drive a target machine.
- `get_task_status` / `cancel_task`: monitor or abort delegated runs.
- Direct policy-gated fleet tools (`list_machines`, `list_windows`, `get_window_state`,
  `click`, `type_text`, `press_key`, `scroll`, `invoke_menu`, `launch_app`, `run_shell`,
  `read_file`, `write_file`, `discover_agents`, `ask_user`, `wait`,
  `browser_prepare`, `browser_state`, `browser_act`).

Every call flows through the same PolicyEngine, ApprovalBroker, Web UI live stream, and AuditLog.
"""

from __future__ import annotations

import hmac
import json
import re
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from cua_fleet.agent import FleetToolExecutor, TaskOrchestrator, build_fleet_tool_definitions
from cua_fleet.config import CallerConfig, FleetConfig

DELEGATION_TOOLS: list[dict[str, Any]] = [
    {
        "name": "delegate_computer_task",
        "description": (
            "Delegate a computer-use goal to the local GLM-5.3 orchestrator on DGX Spark to drive "
            "a machine in your Tailscale fleet. Visible live in the cua-fleet Web UI with human "
            "approval gates for sensitive actions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Natural-language task to accomplish"},
                "machine": {
                    "type": "string",
                    "description": "Optional target machine ID (leave blank for auto-discovery)",
                },
                "max_steps": {"type": "integer", "default": 30},
                "vision": {"type": "boolean", "description": "Override model vision mode for this run"},
                "wait": {
                    "type": "boolean",
                    "default": True,
                    "description": "Wait for completion (true) or return task_id immediately (false)",
                },
            },
            "required": ["goal"],
        },
    },
    {
        "name": "get_task_status",
        "description": "Get current status, step count, and final output of a delegated task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "cancel_task",
        "description": "Cancel a running or waiting delegated task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
]


def resolve_caller(
    request: Request, config: FleetConfig
) -> tuple[str, CallerConfig | None] | None:
    """Authenticate an MCP or API caller via Bearer token, Tailscale-User-Login, or loopback."""
    auth = request.headers.get("authorization", "")
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    ts_login = (request.headers.get("tailscale-user-login") or "").strip().lower()
    explicit_name = (request.headers.get("x-cua-caller") or "").strip()

    configured_tokens = [c for c in config.callers if c.resolve_token()]

    # 1. Exact Bearer token match
    if bearer:
        for c in configured_tokens:
            expected = c.resolve_token() or ""
            if hmac.compare_digest(bearer, expected):
                return (explicit_name or c.id, c)
        return None

    # 2. Tailscale WhoIs identity header (from `tailscale serve`)
    if ts_login:
        for c in config.callers:
            if any(login.lower() == ts_login for login in c.tailscale_logins):
                return (explicit_name or c.id, c)
        return (explicit_name or f"ts:{ts_login}", None)

    # 3. Loopback convenience (this Mac)
    client_host = request.client.host if request.client else ""
    if client_host in ("127.0.0.1", "::1", "testclient", "localhost"):
        return (explicit_name or "local-agent", None)

    # 4. If no caller tokens are configured at all, allow private callers with explicit label
    if not configured_tokens:
        return (explicit_name or f"remote:{client_host}", None)

    return None


def _rpc_result(req_id: Any, result: Any, session_id: str | None = None) -> JSONResponse:
    headers = {"Mcp-Session-Id": session_id} if session_id else {}
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result}, headers=headers)


def _rpc_error(req_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


def build_mcp_router(
    *,
    config: FleetConfig,
    orchestrator: TaskOrchestrator,
    executor: FleetToolExecutor,
) -> APIRouter:
    router = APIRouter()
    direct_tools = build_fleet_tool_definitions()

    @router.post("/mcp")
    async def handle_mcp(request: Request) -> Response:
        resolved = resolve_caller(request, config)
        if resolved is None:
            return Response(status_code=401, content="Unauthorized MCP caller")
        caller_id, caller_cfg = resolved

        try:
            body = await request.json()
        except Exception:
            return _rpc_error(None, -32700, "Parse error")

        if not isinstance(body, dict):
            return _rpc_error(None, -32600, "Invalid Request")

        method = body.get("method")
        req_id = body.get("id")
        params = body.get("params") or {}

        # Notifications have no id -> 202 Accepted
        if req_id is None:
            return Response(status_code=202)

        # Deterministic fallback session per caller so stateless MCP clients keep
        # session-scoped browser bindings across consecutive direct tool calls.
        safe_caller = re.sub(r"[^a-zA-Z0-9._:-]+", "_", caller_id)[:40] or "caller"
        session_id = request.headers.get("mcp-session-id") or f"mcp_{safe_caller}"

        if method == "initialize":
            return _rpc_result(
                req_id,
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "cua-fleet", "version": "0.1.0"},
                },
                session_id=session_id,
            )

        if method == "ping":
            return _rpc_result(req_id, {}, session_id=session_id)

        if method == "tools/list":
            tools: list[dict[str, Any]] = []
            if caller_cfg is None or caller_cfg.can_delegate:
                tools.extend(DELEGATION_TOOLS)
            if caller_cfg is None or caller_cfg.can_call_direct_tools:
                tools.extend(direct_tools)
            return _rpc_result(req_id, {"tools": tools}, session_id=session_id)

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _rpc_error(req_id, -32602, "Invalid tools/call params")

            # Delegation tools
            if tool_name == "delegate_computer_task":
                if caller_cfg is not None and not caller_cfg.can_delegate:
                    return _rpc_result(
                        req_id,
                        {
                            "isError": True,
                            "content": [{"type": "text", "text": "Caller is not permitted to delegate tasks"}],
                        },
                        session_id=session_id,
                    )
                goal = str(arguments.get("goal") or "").strip()
                if not goal:
                    return _rpc_error(req_id, -32602, "Missing required argument 'goal'")
                record = await orchestrator.start_task(
                    goal=goal,
                    caller=f"mcp:{caller_id}",
                    target_machine=arguments.get("machine"),
                    vision=arguments.get("vision"),
                    max_steps=int(arguments.get("max_steps") or config.llm.max_steps),
                )
                if arguments.get("wait", True):
                    record = await orchestrator.wait_for_task(record.id)
                summary = {
                    "task_id": record.id,
                    "status": record.status.value,
                    "target_machine": record.target_machine,
                    "steps": len(record.steps),
                    "final_answer": record.final_answer,
                    "error": record.error,
                }
                return _rpc_result(
                    req_id,
                    {
                        "isError": record.status.value in ("failed", "cancelled"),
                        "content": [{"type": "text", "text": json.dumps(summary, indent=2)}],
                    },
                    session_id=session_id,
                )

            if tool_name == "get_task_status":
                tid = str(arguments.get("task_id") or "")
                rec = orchestrator.get_task(tid)
                if rec is None:
                    return _rpc_result(
                        req_id,
                        {"isError": True, "content": [{"type": "text", "text": f"Task '{tid}' not found"}]},
                        session_id=session_id,
                    )
                return _rpc_result(
                    req_id,
                    {"content": [{"type": "text", "text": rec.model_dump_json(indent=2)}]},
                    session_id=session_id,
                )

            if tool_name == "cancel_task":
                tid = str(arguments.get("task_id") or "")
                rec = await orchestrator.cancel_task(tid)
                if rec is None:
                    return _rpc_result(
                        req_id,
                        {"isError": True, "content": [{"type": "text", "text": f"Task '{tid}' not found"}]},
                        session_id=session_id,
                    )
                return _rpc_result(
                    req_id,
                    {"content": [{"type": "text", "text": f"Cancellation requested for {tid}"}]},
                    session_id=session_id,
                )

            # Direct fleet tools
            if caller_cfg is not None and not caller_cfg.can_call_direct_tools:
                return _rpc_result(
                    req_id,
                    {
                        "isError": True,
                        "content": [{"type": "text", "text": "Caller is not permitted to invoke direct tools"}],
                    },
                    session_id=session_id,
                )

            outcome = await executor.execute(
                tool=tool_name,
                arguments=arguments,
                caller=f"mcp:{caller_id}",
                session_id=session_id,
                allow_screenshots=True,
            )
            content_blocks: list[dict[str, Any]] = []
            if outcome.text:
                content_blocks.append({"type": "text", "text": outcome.text})
            if outcome.screenshot_b64:
                content_blocks.append(
                    {
                        "type": "image",
                        "data": outcome.screenshot_b64,
                        "mimeType": outcome.screenshot_mime,
                    }
                )
            if not content_blocks:
                content_blocks.append({"type": "text", "text": "ok" if outcome.ok else "error"})
            return _rpc_result(
                req_id,
                {"isError": not outcome.ok, "content": content_blocks},
                session_id=session_id,
            )

        return _rpc_error(req_id, -32601, f"Method not found: {method}")

    return router
