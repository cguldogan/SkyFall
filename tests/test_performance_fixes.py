"""Regression tests for KV-cache-stable pruning, get_window_state query forwarding,
type_text(submit=True), huge tool output capping, and hard loop breaking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from cua_fleet.adapters.base import NodeAdapter
from cua_fleet.agent.loop import (
    LLMReply,
    LLMToolCall,
    TaskOrchestrator,
    prune_message_history,
)
from cua_fleet.agent.tools import FleetToolExecutor
from cua_fleet.audit import AuditLog
from cua_fleet.config import FleetConfig, LLMConfig, MachineConfig, MachinePolicy
from cua_fleet.events import EventBus
from cua_fleet.models import NodeHealth, ShellResult, ToolOutcome
from cua_fleet.policy import ApprovalBroker, PolicyEngine
from cua_fleet.registry import FleetRegistry


class RecordingAdapter(NodeAdapter):
    def __init__(self, cfg: MachineConfig, big_response: bool = False) -> None:
        super().__init__(cfg)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.big_response = big_response

    async def health(self) -> NodeHealth:
        return NodeHealth(
            machine_id=self.config.id,
            online=True,
            transport=self.config.transport,
            tier=self.config.tier,
            viewer_mode="none",
        )

    async def call_driver_tool(
        self, tool_name: str, arguments: dict[str, Any], *, session_id: str | None = None
    ) -> ToolOutcome:
        self.calls.append((tool_name, dict(arguments)))
        if tool_name == "get_window_state" and self.big_response:
            return ToolOutcome(ok=True, text="X" * 20_000, effect="confirmed", verified=True)
        return ToolOutcome(ok=True, text=f"{tool_name} ok", effect="confirmed", verified=True)

    async def run_shell(self, command: str, *, timeout_secs: int = 30) -> ShellResult:
        return ShellResult(ok=True, exit_code=0, stdout="", stderr="")


class ScriptedLLM:
    def __init__(self, replies: list[LLMReply]) -> None:
        self._replies = list(replies)
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMReply:
        self.seen_messages.append([dict(m) for m in messages])
        if self._replies:
            return self._replies.pop(0)
        return LLMReply(content="done", tool_calls=[])


def test_prune_message_history_preserves_kv_cache_prefix_across_turns() -> None:
    """Consecutive turns inside a stride block must NOT mutate earlier tool messages."""
    big_tree = "A" * 3000
    base: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
    ]
    # Simulate 4 consecutive turns (lengths 12, 14, 16, 18)
    for i in range(5):
        base.append({"role": "assistant", "content": f"step {i}"})
        base.append({"role": "tool", "tool_call_id": f"c{i}", "content": big_tree})

    p_len12 = prune_message_history(base, max_old_tool_chars=500, prune_stride=10)
    # Turn +1 (len 14)
    turn2 = base + [
        {"role": "assistant", "content": "step 5"},
        {"role": "tool", "tool_call_id": "c5", "content": big_tree},
    ]
    p_len14 = prune_message_history(turn2, max_old_tool_chars=500, prune_stride=10)
    # Turn +2 (len 16)
    turn3 = turn2 + [
        {"role": "assistant", "content": "step 6"},
        {"role": "tool", "tool_call_id": "c6", "content": big_tree},
    ]
    p_len16 = prune_message_history(turn3, max_old_tool_chars=500, prune_stride=10)

    # Every prefix message from p_len12 must stay byte-identical in p_len14 and p_len16!
    assert p_len14[: len(p_len12)] == p_len12
    assert p_len16[: len(p_len14)] == p_len14


@pytest.mark.asyncio
async def test_get_window_state_forwards_query_and_type_text_submit(tmp_path: Path) -> None:
    win = MachineConfig(
        id="win-1",
        name="Windows",
        os="windows",
        tier=1,
        transport="spacesd",
        host="100.64.0.1",
        policy=MachinePolicy(
            allow_shell=True,
            allow_files=True,
            allow_foreground=True,
            require_approval_for_foreground=False,
        ),
    )
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        machines=[win],
    )
    events = EventBus()
    registry = FleetRegistry(cfg, events)
    adapter = RecordingAdapter(win)
    registry._adapters["win-1"] = adapter

    executor = FleetToolExecutor(
        cfg,
        registry,
        PolicyEngine(cfg),
        ApprovalBroker(events),
        AuditLog(tmp_path / "audit.jsonl"),
    )

    # 1. query parameter must be forwarded to cua-driver
    out_q = await executor.execute(
        tool="get_window_state",
        arguments={"machine": "win-1", "pid": 100, "window_id": "200", "query": "Search Amazon"},
        caller="webui",
    )
    assert out_q.ok is True
    assert adapter.calls[0][0] == "get_window_state"
    assert adapter.calls[0][1]["query"] == "Search Amazon"

    # 2. type_text(submit=True) types AND presses Enter in a single tool call
    out_t = await executor.execute(
        tool="type_text",
        arguments={
            "machine": "win-1",
            "pid": 100,
            "window_id": "200",
            "text": "toy trains",
            "submit": True,
        },
        caller="webui",
    )
    assert out_t.ok is True
    assert adapter.calls[1][0] == "type_text"
    assert adapter.calls[2][0] == "press_key"
    assert adapter.calls[2][1]["key"] == "enter"
    assert "submit=true" in out_t.text


@pytest.mark.asyncio
async def test_hard_loop_breaker_and_tool_output_cap(tmp_path: Path) -> None:
    win = MachineConfig(
        id="win-1",
        name="Windows",
        os="windows",
        tier=1,
        transport="spacesd",
        host="100.64.0.1",
    )
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        llm=LLMConfig(max_steps=10),
        machines=[win],
    )
    events = EventBus()
    registry = FleetRegistry(cfg, events)
    registry._adapters["win-1"] = RecordingAdapter(win, big_response=True)

    executor = FleetToolExecutor(
        cfg,
        registry,
        PolicyEngine(cfg),
        ApprovalBroker(events),
        AuditLog(tmp_path / "audit.jsonl"),
    )

    replies = [
        LLMReply(
            content="",
            tool_calls=[
                LLMToolCall(
                    id=f"call_{i}",
                    name="get_window_state",
                    arguments={"machine": "win-1", "pid": 1, "window_id": "99", "query": f"q{i}"},
                )
            ],
        )
        for i in range(5)
    ] + [LLMReply(content="Escalating after loop breaker.", tool_calls=[])]

    llm = ScriptedLLM(replies)
    orch = TaskOrchestrator(
        config=cfg,
        registry=registry,
        executor=executor,
        events=events,
        audit=AuditLog(tmp_path / "audit.jsonl"),
        llm_client=llm,  # type: ignore[arg-type]
    )

    rec = await orch.start_task(goal="Find filter", caller="webui", target_machine="win-1")
    rec = await orch.wait_for_task(rec.id)
    assert rec.final_answer == "Escalating after loop breaker."

    # Check the final prompt seen by the LLM
    final_msgs = llm.seen_messages[-1]
    tool_msgs = [m["content"] for m in final_msgs if m.get("role") == "tool"]
    assert len(tool_msgs) == 5
    # Output was capped instead of sending 20,000 raw chars
    assert "capped at 12000 of 20000 chars" in tool_msgs[-1]
    # Hard loop breaker triggered on the 5th consecutive read-only call
    assert "HARD LOOP BREAKER" in tool_msgs[-1]
