"""Base adapter protocol and MCP response parsing helpers."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from cua_fleet.config import MachineConfig
from cua_fleet.models import NodeHealth, ShellResult, ToolOutcome


class TierViolationError(PermissionError):
    """Raised when an operation violates a machine's security tier."""


def parse_mcp_tool_result(result: dict[str, Any]) -> ToolOutcome:
    """Normalize an MCP tools/call result dict into a ToolOutcome."""
    is_error = bool(result.get("isError", False))
    content = result.get("content")
    text_parts: list[str] = []
    screenshot_b64: str | None = None
    screenshot_mime = "image/png"

    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text_parts.append(str(block.get("text", "")))
            elif btype == "image":
                data = block.get("data")
                if isinstance(data, str) and data:
                    screenshot_b64 = data
                    screenshot_mime = str(block.get("mimeType") or "image/png")
            elif btype == "resource" and isinstance(block.get("resource"), dict):
                res = block["resource"]
                mime = str(res.get("mimeType") or "")
                if mime.startswith("image/") and isinstance(res.get("blob"), str):
                    screenshot_b64 = res["blob"]
                    screenshot_mime = mime
                elif isinstance(res.get("text"), str):
                    text_parts.append(res["text"])

    combined_text = "\n".join(p for p in text_parts if p).strip()
    effect: str | None = None
    verified: bool | None = None
    escalation: dict[str, Any] | None = None

    # cua-driver encodes structured JSON in text blocks or structuredContent
    structured = result.get("structuredContent")
    parsed_json: dict[str, Any] | None = structured if isinstance(structured, dict) else None
    if parsed_json is None and combined_text.startswith("{"):
        try:
            candidate = json.loads(combined_text)
            if isinstance(candidate, dict):
                parsed_json = candidate
        except json.JSONDecodeError:
            parsed_json = None

    if parsed_json is not None:
        if isinstance(parsed_json.get("effect"), str):
            effect = parsed_json["effect"]
        if isinstance(parsed_json.get("verified"), bool):
            verified = parsed_json["verified"]
        if isinstance(parsed_json.get("escalation"), dict):
            escalation = parsed_json["escalation"]
        if parsed_json.get("ok") is False:
            is_error = True

    return ToolOutcome(
        ok=not is_error,
        text=combined_text,
        effect=effect,
        verified=verified,
        escalation=escalation,
        screenshot_b64=screenshot_b64,
        screenshot_mime=screenshot_mime,
        raw=result,
        error=combined_text if is_error else None,
    )


def extract_structured_content(outcome: ToolOutcome) -> dict[str, Any]:
    """Return structured JSON payload from MCP structuredContent or JSON text."""
    if isinstance(outcome.raw, dict):
        sc = outcome.raw.get("structuredContent")
        if isinstance(sc, dict):
            return sc
        if outcome.raw and "content" not in outcome.raw and "structuredContent" not in outcome.raw:
            return outcome.raw
    text = (outcome.text or "").strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


class NodeAdapter(ABC):
    def __init__(self, config: MachineConfig) -> None:
        self.config = config

    @abstractmethod
    async def health(self) -> NodeHealth:
        """Probe node reachability and capabilities."""

    @abstractmethod
    async def call_driver_tool(
        self,
        tool: str,
        arguments: dict[str, Any],
        session_id: str | None = None,
    ) -> ToolOutcome:
        """Invoke a cua-driver tool on the node."""

    async def end_session(self, session_id: str) -> None:
        """Cleanly terminate an agent session / cursor on the target node."""
        return None

    async def run_shell(self, command: str, timeout_secs: int = 60) -> ShellResult:
        raise TierViolationError(
            f"Machine '{self.config.id}' (tier {self.config.tier}) does not permit shell execution"
        )

    async def run_shell_background(self, command: str) -> ShellResult:
        raise TierViolationError(
            f"Machine '{self.config.id}' (tier {self.config.tier}) does not permit background shell execution"
        )

    async def read_file(self, path: str) -> str:
        raise TierViolationError(
            f"Machine '{self.config.id}' (tier {self.config.tier}) does not permit file reads"
        )

    async def write_file(self, path: str, content: str) -> None:
        raise TierViolationError(
            f"Machine '{self.config.id}' (tier {self.config.tier}) does not permit file writes"
        )

    async def close(self) -> None:
        return None
