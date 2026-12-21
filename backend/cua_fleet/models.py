"""Shared domain models for cua-fleet."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class NodeHealth(BaseModel):
    machine_id: str
    online: bool
    latency_ms: float | None = None
    transport: str
    tier: int
    viewer_mode: Literal["spacesd_iframe", "scoped_frames", "none"] = "none"
    viewer_url: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    error: str | None = None
    checked_at: str = Field(default_factory=utc_now)


class ToolOutcome(BaseModel):
    ok: bool = True
    text: str = ""
    effect: str | None = None
    verified: bool | None = None
    escalation: dict[str, Any] | None = None
    screenshot_b64: str | None = None
    screenshot_mime: str = "image/png"
    raw: Any = None
    error: str | None = None


class ShellResult(BaseModel):
    ok: bool
    returncode: int
    stdout: str = ""
    stderr: str = ""


class PolicyAction(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


class PolicyDecision(BaseModel):
    action: PolicyAction
    reason: str
    risk_level: Literal["low", "medium", "high"] = "low"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    APPROVED_SESSION = "approved_session"
    DENIED = "denied"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class ApprovalRequest(BaseModel):
    id: str
    task_id: str | None = None
    caller: str
    machine_id: str
    tool: str
    arguments: dict[str, Any]
    reason: str
    risk_level: Literal["low", "medium", "high"] = "medium"
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: str = Field(default_factory=utc_now)
    resolved_at: str | None = None
    resolved_by: str | None = None


class QuestionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


class UserQuestion(BaseModel):
    id: str
    task_id: str | None = None
    caller: str
    machine_id: str | None = None
    question: str
    context: str = ""
    options: list[str] = Field(default_factory=list)
    status: QuestionStatus = QuestionStatus.PENDING
    answer: str | None = None
    created_at: str = Field(default_factory=utc_now)
    resolved_at: str | None = None


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStep(BaseModel):
    step: int
    kind: Literal["assistant", "tool_call", "tool_result", "approval", "system"]
    timestamp: str = Field(default_factory=utc_now)
    machine_id: str | None = None
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    content: str = ""
    effect: str | None = None
    verified: bool | None = None
    has_screenshot: bool = False


class TaskRecord(BaseModel):
    id: str
    goal: str
    caller: str
    target_machine: str | None = None
    vision: bool = False
    auto_approve: bool = False
    continue_session: bool = True
    session_key: str | None = None
    max_steps: int = 100
    prompt_tokens: int = 0
    completion_tokens: int = 0
    compactions: int = 0
    status: TaskStatus = TaskStatus.QUEUED
    created_at: str = Field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    final_answer: str | None = None
    error: str | None = None
    steps: list[TaskStep] = Field(default_factory=list)


class FrameSnapshot(BaseModel):
    machine_id: str
    image_b64: str
    mime: str = "image/png"
    source: str = "window_state"
    window_title: str | None = None
    captured_at: str = Field(default_factory=utc_now)


class AuditEntry(BaseModel):
    timestamp: str = Field(default_factory=utc_now)
    event: str
    caller: str
    task_id: str | None = None
    machine_id: str | None = None
    tool: str | None = None
    decision: str | None = None
    ok: bool | None = None
    effect: str | None = None
    duration_ms: float | None = None
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
