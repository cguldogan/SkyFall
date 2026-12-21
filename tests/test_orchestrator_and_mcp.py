"""Tests for GLM-5.3 orchestrator loop, rolling screenshot pruning, and Fleet MCP server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cua_fleet.adapters.base import NodeAdapter
from cua_fleet.agent import LLMReply, LLMToolCall, prune_message_history
from cua_fleet.app import create_app
from cua_fleet.config import CallerConfig, FleetConfig, LLMConfig, MachineConfig, MachinePolicy
from cua_fleet.models import NodeHealth, ShellResult, ToolOutcome
from fastapi.testclient import TestClient


class FakeAdapter(NodeAdapter):
    def __init__(self, config: MachineConfig) -> None:
        super().__init__(config)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.ended_sessions: list[str] = []

    async def health(self) -> NodeHealth:
        return NodeHealth(
            machine_id=self.config.id,
            online=True,
            latency_ms=1.2,
            transport=self.config.transport,
            tier=self.config.tier,
            viewer_mode="spacesd_iframe" if self.config.transport == "spacesd" else "scoped_frames",
        )

    async def call_driver_tool(
        self, tool: str, arguments: dict[str, Any], session_id: str | None = None
    ) -> ToolOutcome:
        self.calls.append((tool, arguments))
        if tool == "list_windows":
            return ToolOutcome(
                ok=True,
                text=json.dumps({"windows": [{"pid": 42, "window_id": "w1", "title": "Calculator"}]}),
                effect="confirmed",
                verified=True,
            )
        if tool == "get_window_state":
            return ToolOutcome(
                ok=True,
                text=json.dumps({"elements": [{"element_token": "tok_1", "role": "button", "label": "="}]}),
                effect="confirmed",
                verified=True,
                screenshot_b64="iVBORw0KGgo=",
            )
        return ToolOutcome(ok=True, text='{"ok": true, "effect": "confirmed"}', effect="confirmed", verified=True)

    async def run_shell(self, command: str, timeout_secs: int = 60) -> ShellResult:
        self.calls.append(("run_shell", {"command": command}))
        return ShellResult(ok=True, returncode=0, stdout=f"ran: {command}\n")

    async def end_session(self, session_id: str) -> None:
        self.ended_sessions.append(session_id)


class ScriptedLLM:
    def __init__(self, replies: list[LLMReply]) -> None:
        self._replies = list(replies)
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMReply:
        self.seen_messages.append(messages)
        return self._replies.pop(0)


def test_prune_message_history_keeps_recent_screenshots() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "s1"}, {"type": "image_url", "image_url": {"url": "data:1"}}]},
        {"role": "user", "content": [{"type": "text", "text": "s2"}, {"type": "image_url", "image_url": {"url": "data:2"}}]},
        {"role": "user", "content": [{"type": "text", "text": "s3"}, {"type": "image_url", "image_url": {"url": "data:3"}}]},
    ]
    pruned = prune_message_history(msgs, max_retained_screenshots=1)
    assert all(p.get("type") != "image_url" for p in pruned[1]["content"])
    assert all(p.get("type") != "image_url" for p in pruned[2]["content"])
    assert any(p.get("type") == "image_url" for p in pruned[3]["content"])


def test_mcp_delegation_and_direct_tools(tmp_path: Path) -> None:
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        llm=LLMConfig(model="glm-5.3", vision=False),
        callers=[CallerConfig(id="mac-agent", token="tok-123")],
        machines=[
            MachineConfig(
                id="dev-box",
                name="Dev Box",
                os="linux",
                tier=1,
                transport="spacesd",
                host="100.64.0.5",
                policy=MachinePolicy(allow_shell=True, allow_files=True, require_approval_for_shell=False),
            )
        ],
    )
    scripted = ScriptedLLM(
        [
            LLMReply(
                content="Checking hostname via shell.",
                tool_calls=[LLMToolCall(id="c1", name="run_shell", arguments={"machine": "dev-box", "command": "hostname"})],
            ),
            LLMReply(content="Hostname checked: ran: hostname", tool_calls=[]),
        ]
    )
    app = create_app(cfg, llm_client=scripted, probe_on_startup=False)
    fake = FakeAdapter(cfg.machines[0])
    app.state.registry._adapters["dev-box"] = fake

    with TestClient(app) as client:
        # Unauthorized bearer token fails 401
        bad = client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert bad.status_code == 401

        auth_headers = {"Authorization": "Bearer tok-123", "X-Cua-Caller": "claude@mac-1"}
        # Initialize
        init_res = client.post(
            "/mcp",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init_res.status_code == 200
        assert "mcp-session-id" in init_res.headers

        # List tools includes delegate_computer_task + 14 direct tools
        list_res = client.post(
            "/mcp",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        names = [t["name"] for t in list_res.json()["result"]["tools"]]
        assert "delegate_computer_task" in names
        assert "list_machines" in names
        assert "get_window_state" in names

        # Delegate task via MCP -> runs scripted GLM-5.3 loop -> returns summary
        del_res = client.post(
            "/mcp",
            headers=auth_headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "delegate_computer_task",
                    "arguments": {"goal": "Check hostname", "machine": "dev-box", "wait": True},
                },
            },
        )
        assert del_res.status_code == 200
        result_block = del_res.json()["result"]
        assert result_block["isError"] is False
        summary = json.loads(result_block["content"][0]["text"])
        assert summary["status"] == "completed"
        assert "ran: hostname" in summary["final_answer"]
        assert len(fake.ended_sessions) == 1

        # Audit log recorded both tool execution and task completion with MCP caller identity
        audit_res = client.get("/api/v1/audit")
        assert audit_res.status_code == 200
        callers = {e["caller"] for e in audit_res.json()}
        assert "mcp:claude@mac-1" in callers


def test_enhance_prompt_endpoint(tmp_path: Path) -> None:
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        machines=[
            MachineConfig(
                id="win-1",
                name="Win 1",
                os="windows",
                tier=1,
                transport="spacesd",
                host="100.64.0.9",
                policy=MachinePolicy(allow_shell=True),
            )
        ],
    )
    scripted = ScriptedLLM(
        [
            LLMReply(
                content="1. Open PowerShell on win-1.\n2. Run `claude` and verify the CLI prompt is ready.",
                tool_calls=[],
            )
        ]
    )
    app = create_app(cfg, llm_client=scripted, probe_on_startup=False)
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/prompt/enhance",
            json={"goal": "open ps claude", "target_machine": "win-1"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["ok"] is True
        assert "PowerShell" in data["enhanced"]


def test_multiturn_session_memory_tokens_compaction_and_custom_prompt(tmp_path: Path) -> None:
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        llm=LLMConfig(model="glm-5.3", context_window=10000, compact_threshold_ratio=0.7),
        machines=[
            MachineConfig(
                id="win-1",
                name="Win 1",
                os="windows",
                tier=1,
                transport="spacesd",
                host="100.64.0.9",
                policy=MachinePolicy(allow_shell=True, require_approval_for_shell=False),
            )
        ],
    )
    scripted = ScriptedLLM(
        [
            # Turn 1 reply
            LLMReply(
                content="Built todo-app at C:\\todo\\index.html on port 3000.",
                tool_calls=[],
                prompt_tokens=1200,
                completion_tokens=80,
            ),
            # Turn 2 reply (sees Turn 1!)
            LLMReply(
                content="Opened http://localhost:3000 in Chrome.",
                tool_calls=[],
                prompt_tokens=1600,
                completion_tokens=40,
            ),
            # Manual compaction summary reply (triggered after adding extra messages)
            LLMReply(
                content="- Built todo-app at C:\\todo\\index.html\n- Opened http://localhost:3000",
                tool_calls=[],
                prompt_tokens=900,
                completion_tokens=30,
            ),
        ]
    )
    app = create_app(cfg, llm_client=scripted, probe_on_startup=False)
    app.state.registry._adapters["win-1"] = FakeAdapter(cfg.machines[0])

    with TestClient(app) as client:
        # Customize system prompt via Settings API
        sp = client.put(
            "/api/v1/settings/llm",
            json={"system_prompt": "Custom test system prompt for fleet."},
        )
        assert sp.status_code == 200
        assert sp.json()["llm"]["is_custom_system_prompt"] is True

        # Turn 1
        t1 = client.post(
            "/api/v1/tasks",
            json={"goal": "Build todo app", "target_machine": "win-1", "continue_session": True, "wait": True},
        )
        assert t1.status_code == 200
        assert t1.json()["prompt_tokens"] == 1200
        assert scripted.seen_messages[0][0]["content"] == "Custom test system prompt for fleet."

        # Turn 2 follows up with memory of Turn 1
        t2 = client.post(
            "/api/v1/tasks",
            json={"goal": "Now open it in Chrome", "target_machine": "win-1", "continue_session": True, "wait": True},
        )
        assert t2.status_code == 200
        assert t2.json()["prompt_tokens"] == 1600
        # Turn 2 message history includes Turn 1's assistant reply
        turn2_contents = " ".join(str(m.get("content", "")) for m in scripted.seen_messages[1])
        assert "Built todo-app" in turn2_contents

        # Sessions API reports live usage
        sessions = client.get("/api/v1/sessions").json()
        assert len(sessions) == 1
        assert sessions[0]["turns"] == 2
        assert sessions[0]["prompt_tokens"] == 1600

        # Pad session messages so compact_session summarizes older middle turns
        sess = app.state.orchestrator.get_session("win-1")
        sess.messages.extend(
            [{"role": "user", "content": f"extra {i}"} for i in range(4)]
        )
        comp = client.post("/api/v1/sessions/win-1/compact")
        assert comp.status_code == 200
        assert comp.json()["compactions"] == 1

        # Reset session clears memory cleanly
        rst = client.delete("/api/v1/sessions/win-1")
        assert rst.status_code == 200
        assert rst.json()["turns"] == 0


