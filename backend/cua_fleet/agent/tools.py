"""Compact fleet tool schema and unified policy-gated executor.

Shared by BOTH the LLM agent orchestrator loop and the Fleet MCP server for
on-device agents, ensuring identical policy enforcement, approvals, leases,
browser CDP binding caches, frame caching, and audit logging.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from cua_fleet.adapters.base import extract_structured_content
from cua_fleet.audit import AuditLog
from cua_fleet.config import FleetConfig
from cua_fleet.models import (
    ApprovalStatus,
    AuditEntry,
    FrameSnapshot,
    PolicyAction,
    QuestionStatus,
    ToolOutcome,
)
from cua_fleet.policy import ApprovalBroker, PolicyEngine, QuestionBroker
from cua_fleet.registry import FleetRegistry

KNOWN_CODING_AGENTS = [
    "claude",
    "codex",
    "opencode",
    "gemini",
    "aider",
    "cursor",
    "kimi",
    "qwen",
    "hermes",
    "droid",
    "antigravity",
    "gh",
]

_DOUBLE_WRAPPED_PS_RE = re.compile(
    r"^\s*(?:powershell|pwsh)(?:\.exe)?\b[^\n]*?(?:-Command|-c)\s+\"[^\n]*\$",
    re.IGNORECASE,
)
_WINDOW_LINE_PID_RE = re.compile(r"pid[=:]\s*(\d+)", re.IGNORECASE)
_WINDOW_LINE_WID_RE = re.compile(r"window_id[=:]\s*(0x[0-9a-fA-F]+|\d+)", re.IGNORECASE)


def _normalize_window_id(raw: Any) -> str:
    """Clean LLM-corrupted window_id strings like '590 \"590688\"' or '5 Google Chrome'."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return s
    if re.fullmatch(r"0x[0-9a-fA-F]+", s):
        return str(int(s, 16))
    quoted = re.findall(r'"(\d+)"', s)
    if quoted:
        return max(quoted, key=len)
    hex_m = re.search(r"\b(0x[0-9a-fA-F]+)\b", s)
    if hex_m:
        return str(int(hex_m.group(1), 16))
    nums = re.findall(r"\b(\d+)\b", s)
    if nums:
        return max(nums, key=len)
    return s


def _window_id_to_int(wid: str) -> int | str:
    norm = _normalize_window_id(wid)
    if norm.isdigit():
        return int(norm)
    return norm


def _find_window_for_pid(win_outcome: ToolOutcome, target_pid: int) -> str | None:
    """Extract first window_id belonging to target_pid from list_windows output."""
    sc = extract_structured_content(win_outcome)
    windows = sc.get("windows") if isinstance(sc, dict) else None
    if isinstance(windows, list):
        for w in windows:
            if not isinstance(w, dict):
                continue
            try:
                wpid = int(w.get("pid", -1))
            except (TypeError, ValueError):
                continue
            if wpid == target_pid and w.get("window_id") is not None:
                return _normalize_window_id(w["window_id"])

    text = win_outcome.text or ""
    for line in text.splitlines():
        pm = _WINDOW_LINE_PID_RE.search(line)
        wm = _WINDOW_LINE_WID_RE.search(line)
        if pm and wm:
            try:
                if int(pm.group(1)) == target_pid:
                    return _normalize_window_id(wm.group(1))
            except ValueError:
                continue
    return None


def _extract_binding(bind_outcome: ToolOutcome) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    """Extract (target_id, tab_id, tabs) from get_browser_state bind-mode response."""
    sc = extract_structured_content(bind_outcome)
    target_id: str | None = None
    tab_id: str | None = None
    tabs: list[dict[str, Any]] = []

    if isinstance(sc, dict):
        if isinstance(sc.get("target_id"), str) and sc["target_id"]:
            target_id = sc["target_id"]
        raw_tabs = sc.get("tabs")
        if isinstance(raw_tabs, list):
            tabs = [t for t in raw_tabs if isinstance(t, dict)]
            # Prefer active == True, else first tab
            for t in tabs:
                if t.get("active") is True and t.get("tab_id"):
                    tab_id = str(t["tab_id"])
                    break
            if not tab_id and tabs and tabs[0].get("tab_id"):
                tab_id = str(tabs[0]["tab_id"])

    text = bind_outcome.text or ""
    if not target_id:
        m = re.search(r"target_id[=:\s\"']+([A-Za-z0-9_.:-]+)", text)
        if m:
            target_id = m.group(1)
    if not tab_id:
        m = re.search(r"tab_id[=:\s\"']+([A-Za-z0-9_.:-]+)", text)
        if m:
            tab_id = m.group(1)

    return target_id, tab_id, tabs


def _is_stale_window_or_fg_lock(outcome: ToolOutcome) -> bool:
    if outcome.ok:
        return False
    low = f"{outcome.text or ''} {outcome.error or ''}".lower()
    return any(
        needle in low
        for needle in (
            "no window with window_id",
            "window not found",
            "invalid window_id",
            "stale window",
            "foreground_unavailable",
        )
    )


def _needs_foreground_escalation(outcome: ToolOutcome) -> bool:
    if outcome.ok:
        return False
    if isinstance(outcome.escalation, dict):
        esc_str = json.dumps(outcome.escalation).lower()
        if "foreground" in esc_str:
            return True
    low = f"{outcome.text or ''} {outcome.error or ''}".lower()
    return "background_unavailable" in low and "foreground" in low


def _truncate_window_list(text: str, max_lines: int = 25, max_chars: int = 1800) -> str:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) > max_lines:
        extra = len(lines) - max_lines
        lines = lines[:max_lines] + [f"... ({extra} more windows omitted)"]
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        return joined[:max_chars] + "\n... [truncated]"
    return joined


def _format_browser_snapshot(outcome: ToolOutcome) -> ToolOutcome:
    """Render cua-driver semantic_v2 structuredContent (page, outline, refs) into outcome.text.

    cua-driver puts only a 1-line summary in content[0].text while placing the real
    page title, URL, outline, action refs, and continuation token in structuredContent.
    """
    if not outcome.ok:
        return outcome
    sc = extract_structured_content(outcome)
    if not sc or sc.get("mode") != "snapshot":
        return outcome

    parts: list[str] = []
    if outcome.text:
        parts.append(outcome.text)

    page = sc.get("page")
    if isinstance(page, dict):
        title = str(page.get("title") or "").strip()
        url = str(page.get("url") or "").strip()
        if title or url:
            parts.append(f"Page: {title} ({url})" if title else f"Page: {url}")

    snap = sc.get("snapshot")
    if isinstance(snap, dict):
        meta_bits: list[str] = []
        if snap.get("id"):
            meta_bits.append(f"id={snap['id']}")
        if snap.get("complete") is False:
            meta_bits.append("complete=false")
        if snap.get("continuation"):
            meta_bits.append(f"continuation={snap['continuation']}")
        if meta_bits:
            parts.append("Snapshot: " + ", ".join(meta_bits))
        if snap.get("hint"):
            parts.append(f"Hint: {snap['hint']}")

    outline = sc.get("outline")
    if isinstance(outline, str) and outline.strip():
        parts.append("\n[Page Outline]\n" + outline.strip()[:7000])
    elif isinstance(outline, list) and outline:
        lines: list[str] = []
        for item in outline[:120]:
            if isinstance(item, str):
                lines.append(item)
            elif isinstance(item, dict):
                ref = item.get("ref") or item.get("id") or ""
                role = item.get("role") or item.get("kind") or ""
                txt = item.get("text") or item.get("label") or item.get("name") or ""
                prefix = f"[{ref}] " if ref else ""
                lines.append(f"- {prefix}{role} {txt}".strip())
        if lines:
            parts.append("\n[Page Outline]\n" + "\n".join(lines)[:7000])

    refs = sc.get("refs")
    if isinstance(refs, list) and refs:
        ref_lines: list[str] = []
        for r in refs[:80]:
            if not isinstance(r, dict):
                continue
            rid = r.get("ref") or ""
            role = r.get("role") or r.get("kind") or r.get("node") or ""
            label = str(r.get("label") or r.get("name") or r.get("text") or "").strip()[:100]
            actions = r.get("actions")
            act_str = f" actions={actions}" if isinstance(actions, list) and actions else ""
            ref_lines.append(f"- [{rid}] {role} {label!r}{act_str}")
        if ref_lines:
            extra = f"\n... ({len(refs) - 80} more refs; use `query` to filter)" if len(refs) > 80 else ""
            parts.append("\n[Action Refs]\n" + "\n".join(ref_lines)[:5000] + extra)

    content_refs = sc.get("content_refs")
    if isinstance(content_refs, list) and content_refs and not outline:
        c_lines: list[str] = []
        for cr in content_refs[:60]:
            if not isinstance(cr, dict):
                continue
            rid = cr.get("ref") or ""
            txt = str(cr.get("text") or cr.get("label") or "").strip()[:140]
            if txt:
                c_lines.append(f"- [{rid}] {txt}")
        if c_lines:
            parts.append("\n[Page Content]\n" + "\n".join(c_lines)[:5000])

    rendered = "\n".join(parts).strip()
    return outcome.model_copy(update={"text": rendered})


def build_fleet_tool_definitions() -> list[dict[str, Any]]:
    """Return the compact fleet tool JSON schemas (MCP-compatible inputSchema format)."""
    return [
        {
            "name": "list_machines",
            "description": (
                "List all machines in the fleet with OS, security tier (1=full, 2=sensitive GUI-only), "
                "online status, capabilities, and tags. Call this first when unsure which machine to target."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "list_windows",
            "description": "List open apps and windows (pid, window_id, title, app) on a target machine.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string", "description": "Target machine ID"},
                },
                "required": ["machine"],
            },
        },
        {
            "name": "launch_app",
            "description": (
                "Launch an application or open URLs on a target machine. Pass `app` (or `name` / `bundle_id` / `path` / `aumid`) "
                "and optional `urls` (to open a page and leave it open for the user). "
                "macOS examples: 'com.apple.Calculator', 'Google Chrome'; "
                "Windows examples: 'wt.exe' (Windows Terminal), 'pwsh.exe', 'chrome.exe', 'msedge.exe', 'calc.exe', 'notepad.exe'; "
                "Linux: executable name or path. For reading/interacting with web pages as an agent, prefer `browser_prepare`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "app": {"type": "string", "description": "App name, bundle ID, or executable path"},
                    "name": {"type": "string", "description": "Alias for app name"},
                    "path": {"type": "string", "description": "Explicit executable path"},
                    "bundle_id": {"type": "string", "description": "macOS bundle ID"},
                    "aumid": {"type": "string", "description": "Windows AppUserModelID"},
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional URLs to open in the launched browser/app (stays open after task ends)",
                    },
                    "additional_arguments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional extra CLI arguments for the launched app",
                    },
                },
                "required": ["machine"],
            },
        },
        {
            "name": "get_window_state",
            "description": (
                "Inspect a window's accessibility tree (with element_token handles) and optionally a screenshot. "
                "Prefer include_screenshot=false first and pass `query` to narrow large web/app trees."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer", "description": "Process ID from list_windows"},
                    "window_id": {"type": "string", "description": "Window ID from list_windows"},
                    "query": {
                        "type": "string",
                        "description": "Optional text filter to find matching elements (e.g. 'Search', 'Delivery Day')",
                    },
                    "max_elements": {"type": "integer", "default": 100},
                    "max_depth": {"type": "integer", "default": 6},
                    "include_screenshot": {"type": "boolean", "default": False},
                },
                "required": ["machine", "pid", "window_id"],
            },
        },
        {
            "name": "click",
            "description": (
                "Click a UI element in a window. Prefer element_token from get_window_state (background, verified). "
                "Fall back to x,y coordinates only when the element has no token."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "element_token": {"type": "string"},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                    "clicks": {"type": "integer", "default": 1},
                    "delivery_mode": {
                        "type": "string",
                        "enum": ["background", "foreground"],
                        "default": "background",
                    },
                },
                "required": ["machine", "pid", "window_id"],
            },
        },
        {
            "name": "type_text",
            "description": (
                "Type text into a window field. Batch full strings into one call. "
                "Pass element_token or x,y to focus the field first. Set submit=true to press Enter immediately afterward."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "text": {"type": "string"},
                    "element_token": {"type": "string"},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "submit": {
                        "type": "boolean",
                        "default": False,
                        "description": "If true, automatically presses Enter right after typing (saves an LLM turn).",
                    },
                    "delivery_mode": {
                        "type": "string",
                        "enum": ["background", "foreground"],
                        "default": "background",
                    },
                },
                "required": ["machine", "pid", "window_id", "text"],
            },
        },
        {
            "name": "press_key",
            "description": "Press a key or hotkey combination (e.g. 'enter', 'escape', 'cmd+s', 'ctrl+c') in a window.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "key": {"type": "string", "description": "Single key or '+'-joined hotkey like 'cmd+l'"},
                    "delivery_mode": {
                        "type": "string",
                        "enum": ["background", "foreground"],
                        "default": "background",
                    },
                },
                "required": ["machine", "pid", "window_id", "key"],
            },
        },
        {
            "name": "scroll",
            "description": "Scroll inside a window.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "default": "down"},
                    "amount": {"type": "integer", "default": 5},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "delivery_mode": {
                        "type": "string",
                        "enum": ["background", "foreground"],
                        "default": "background",
                    },
                },
                "required": ["machine", "pid", "window_id"],
            },
        },
        {
            "name": "invoke_menu",
            "description": "Trigger a native application menu bar item by path (e.g. ['File', 'Save']).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "path": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["machine", "pid", "window_id", "path"],
            },
        },
        {
            "name": "run_shell",
            "description": (
                "Run a shell command on a Tier 1 machine (forbidden on Tier 2 sensitive machines). "
                "On Windows, `command` ALREADY runs directly as a PowerShell script (UTF-8, -EncodedCommand) — "
                "NEVER wrap it in `powershell -Command \"...\"`. "
                "Set `background=true` for long-running commands (e.g. `claude -p`, builds, dev servers) to launch "
                "detached and get `{pid, log_path}` immediately, then use `wait` + `read_file` to track progress."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "command": {"type": "string"},
                    "timeout_secs": {
                        "type": "integer",
                        "default": 60,
                        "minimum": 1,
                        "maximum": 240,
                    },
                    "background": {
                        "type": "boolean",
                        "default": False,
                        "description": "Launch detached with redirected log files and return {pid, log_path} immediately",
                    },
                },
                "required": ["machine", "command"],
            },
        },
        {
            "name": "read_file",
            "description": "Read a text file from a Tier 1 machine. Forbidden on Tier 2 sensitive machines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["machine", "path"],
            },
        },
        {
            "name": "write_file",
            "description": "Write literal text to a file on a Tier 1 machine. Forbidden on Tier 2 sensitive machines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["machine", "path", "content"],
            },
        },
        {
            "name": "discover_agents",
            "description": (
                "Discover which coding / AI agents (e.g. claude, codex, opencode, gemini, cursor, aider) "
                "are installed or running on a target machine so you can pick the requested or best available agent "
                "to develop an app."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string", "description": "Target machine ID"},
                },
                "required": ["machine"],
            },
        },
        {
            "name": "ask_user",
            "description": (
                "Pop up a clear question dialog on the operator's Web UI when the request is genuinely ambiguous "
                "or missing critical details (for example: what kind of app to build, which coding agent to use if "
                "multiple exist, or where to put the project). Wait for their answer and then continue."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Short, clear question for the user"},
                    "context": {
                        "type": "string",
                        "description": "Optional brief context (e.g. which agents or folders you found)",
                    },
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional 2-4 quick-pick answer choices",
                    },
                    "machine": {
                        "type": "string",
                        "description": "Optional machine ID this question relates to",
                    },
                },
                "required": ["question"],
            },
        },
        {
            "name": "wait",
            "description": (
                "Pause for 1 to 60 seconds while a long-running task (such as Claude Code developing an app, "
                "a build, or a download) progresses. ALWAYS use `wait` between status checks instead of "
                "tight-polling `get_window_state` every few seconds."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 60,
                        "default": 15,
                    },
                    "reason": {"type": "string", "description": "What you are waiting for"},
                },
                "required": ["seconds"],
            },
        },
        {
            "name": "browser_prepare",
            "description": (
                "Launch an isolated CDP-enabled Chromium window (no profile picker), bind its active tab, "
                "optionally navigate to `url`, and return `{pid, window_id, target_id, tab_id}` plus an initial "
                "`semantic_v2` page snapshot in one call. Use this when reading or interacting with web pages. "
                "Note: isolated browser windows close when the task ends — use `launch_app(urls=[url])` when "
                "you want a page left open on screen for the user."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "url": {"type": "string", "description": "Optional URL to navigate to immediately"},
                    "profile_name": {
                        "type": "string",
                        "description": "Optional named isolated profile (omit for fresh isolated_new profile)",
                    },
                },
                "required": ["machine"],
            },
        },
        {
            "name": "browser_state",
            "description": (
                "Read structured `semantic_v2` DOM state (outline + action refs) of a Chromium tab over CDP. "
                "After `browser_prepare`, you can omit `target_id`/`tab_id` to use the active bound tab, "
                "or pass `pid` + `window_id` to auto-bind and snapshot. Use `query`, `scope_ref`, or `continuation` "
                "to filter or paginate large pages."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "target_id": {"type": "string"},
                    "tab_id": {"type": "string"},
                    "pid": {"type": "integer"},
                    "window_id": {"type": "string"},
                    "query": {"type": "string", "description": "Optional text filter for semantic_v2 snapshot"},
                    "scope_ref": {"type": "string", "description": "Optional subtree ref to inspect"},
                    "continuation": {"type": "string", "description": "Pagination token from prior snapshot"},
                    "include_screenshot": {"type": "boolean", "default": False},
                },
                "required": ["machine"],
            },
        },
        {
            "name": "browser_act",
            "description": (
                "Perform a typed CDP browser action (navigate, click, type) on a bound Chromium tab. "
                "You may omit `target_id`/`tab_id` after `browser_prepare` to act on the active bound tab."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "action": {"type": "string", "enum": ["navigate", "click", "type"]},
                    "target_id": {"type": "string"},
                    "tab_id": {"type": "string"},
                    "url": {"type": "string"},
                    "ref": {"type": "string"},
                    "text": {"type": "string"},
                    "replace": {"type": "boolean", "default": True},
                    "input_route": {
                        "type": "string",
                        "enum": ["trusted", "dom_event"],
                        "description": "Click route ('dom_event' avoids window activation on Linux background clicks)",
                    },
                    "delivery_mode": {
                        "type": "string",
                        "enum": ["background", "foreground"],
                        "default": "background",
                    },
                },
                "required": ["machine", "action"],
            },
        },
    ]


def to_openai_tools(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": d["name"],
                "description": d["description"],
                "parameters": d["inputSchema"],
            },
        }
        for d in definitions
    ]


class FleetToolExecutor:
    def __init__(
        self,
        config: FleetConfig,
        registry: FleetRegistry,
        policy: PolicyEngine,
        approvals: ApprovalBroker,
        audit: AuditLog,
        questions: QuestionBroker | None = None,
    ) -> None:
        self._config = config
        self._registry = registry
        self._policy = policy
        self._approvals = approvals
        self._audit = audit
        self._questions = questions
        # Session-scoped browser bindings: (machine_id, session_id, pid, window_id) -> (target_id, tab_id)
        self._browser_bindings: dict[tuple[str, str, int, str], tuple[str, str]] = {}
        # Active browser binding per (machine_id, session_id)
        self._active_browser: dict[tuple[str, str], dict[str, Any]] = {}
        # Windows known to require foreground delivery for type_text / press_key:
        # (machine_id, pid, window_id, tool)
        self._fg_key_windows: set[tuple[str, int, str, str]] = set()

    def clear_session(self, session_id: str) -> None:
        """Drop session-scoped browser bindings after a task/session ends."""
        if not session_id:
            return
        for key in [k for k in self._browser_bindings if k[1] == session_id]:
            self._browser_bindings.pop(key, None)
        for key in [k for k in self._active_browser if k[1] == session_id]:
            self._active_browser.pop(key, None)

    async def _evaluate_and_approve(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        caller: str,
        machine,
        task_id: str | None,
        auto_approve: bool,
    ) -> tuple[str | None, ToolOutcome | None]:
        """Run PolicyEngine + ApprovalBroker outside any machine lease.

        Returns `(effective_decision, None)` on allow/approve, or `(None, denial_outcome)`.
        """
        machine_id = arguments.get("machine")
        decision = self._policy.evaluate(
            caller=caller,
            machine=machine,
            tool=tool,
            arguments=arguments,
        )
        if decision.action == PolicyAction.DENY:
            self._audit.record(
                AuditEntry(
                    event="tool_denied",
                    caller=caller,
                    task_id=task_id,
                    machine_id=str(machine_id) if machine_id else None,
                    tool=tool,
                    decision="deny",
                    ok=False,
                    summary=decision.reason,
                    details={"arguments": _redact_args(arguments)},
                )
            )
            return None, ToolOutcome(
                ok=False,
                text=f"POLICY DENIED: {decision.reason}",
                error=decision.reason,
            )

        effective_decision = decision.action.value
        if decision.action == PolicyAction.REQUIRE_APPROVAL:
            assert machine is not None
            # High-risk / system-security actions ALWAYS require explicit human approval, even with auto_approve
            if auto_approve and decision.risk_level != "high":
                effective_decision = "auto_approved"
            else:
                approval_status = await self._approvals.request_approval(
                    task_id=task_id,
                    session_key=task_id or caller,
                    caller=caller,
                    machine_id=machine.id,
                    tool=tool,
                    arguments=_redact_args(arguments),
                    reason=decision.reason,
                    risk_level=decision.risk_level,
                )
                if approval_status not in (ApprovalStatus.APPROVED, ApprovalStatus.APPROVED_SESSION):
                    msg = f"Approval {approval_status.value}: {decision.reason}"
                    self._audit.record(
                        AuditEntry(
                            event="tool_approval_rejected",
                            caller=caller,
                            task_id=task_id,
                            machine_id=machine.id,
                            tool=tool,
                            decision=approval_status.value,
                            ok=False,
                            summary=msg,
                        )
                    )
                    return None, ToolOutcome(ok=False, text=msg, error=msg)
                effective_decision = approval_status.value

        return effective_decision, None

    async def execute(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        caller: str,
        task_id: str | None = None,
        session_id: str | None = None,
        allow_screenshots: bool = False,
        auto_approve: bool = False,
    ) -> ToolOutcome:
        started = time.perf_counter()
        eff_args = dict(arguments)
        machine_id = eff_args.get("machine")
        machine = self._registry.get_config(str(machine_id)) if machine_id else None

        # Normalize noisy window_id values up front (before cache lookup & dispatch)
        if "window_id" in eff_args and eff_args["window_id"] is not None:
            eff_args["window_id"] = _normalize_window_id(eff_args["window_id"])

        # Fast-refuse double-wrapped Windows PowerShell commands before policy/dispatch (0ms hint)
        if (
            tool == "run_shell"
            and machine is not None
            and machine.os == "windows"
            and isinstance(eff_args.get("command"), str)
            and _DOUBLE_WRAPPED_PS_RE.search(eff_args["command"])
        ):
            hint = (
                "Refused before execution: On Windows, `run_shell` ALREADY executes directly inside "
                "PowerShell (UTF-8, -EncodedCommand). Do NOT wrap your script in "
                "`powershell -Command \"...\"` because outer double quotes strip `$variables`. "
                "Re-run `run_shell` with the raw PowerShell script directly in `command`."
            )
            self._audit.record(
                AuditEntry(
                    event="tool_executed",
                    caller=caller,
                    task_id=task_id,
                    machine_id=machine.id,
                    tool=tool,
                    decision="fast_refuse_hint",
                    ok=False,
                    effect="refused",
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                    summary=hint[:200],
                    details={"arguments": _redact_args(eff_args)},
                )
            )
            return ToolOutcome(ok=False, text=hint, effect="refused", verified=False, error=hint)

        # If this exact (machine, pid, window_id, tool) previously required foreground keys,
        # promote BEFORE PolicyEngine so policy + approval evaluate delivery_mode="foreground".
        if (
            machine is not None
            and tool in ("type_text", "press_key")
            and "delivery_mode" not in eff_args
            and eff_args.get("pid") is not None
            and eff_args.get("window_id")
        ):
            try:
                cache_key = (machine.id, int(eff_args["pid"]), str(eff_args["window_id"]), tool)
                if cache_key in self._fg_key_windows and machine.policy.allow_foreground:
                    eff_args["delivery_mode"] = "foreground"
            except (TypeError, ValueError):
                pass

        # 1 & 2. Policy check + Human-in-the-loop approval gate (OUTSIDE any machine lease)
        effective_decision, denied_outcome = await self._evaluate_and_approve(
            tool=tool,
            arguments=eff_args,
            caller=caller,
            machine=machine,
            task_id=task_id,
            auto_approve=auto_approve,
        )
        if denied_outcome is not None:
            return denied_outcome
        assert effective_decision is not None

        # 3. Fleet discovery / local wait / ask_user (no machine lock needed)
        if tool == "ask_user":
            if self._questions is None:
                return ToolOutcome(
                    ok=False,
                    text="Interactive user questions are unavailable in this runtime; proceed with best judgment.",
                    error="question_broker_unavailable",
                )
            question_txt = str(eff_args.get("question") or "").strip()
            if not question_txt:
                return ToolOutcome(ok=False, text="ask_user requires a non-empty 'question'", error="missing_question")
            raw_opts = eff_args.get("options")
            opts = [str(o) for o in raw_opts if str(o).strip()][:6] if isinstance(raw_opts, list) else []
            q_status, answer = await self._questions.ask(
                task_id=task_id,
                caller=caller,
                machine_id=str(machine_id) if machine_id else None,
                question=question_txt,
                context=str(eff_args.get("context") or ""),
                options=opts,
            )
            self._audit.record(
                AuditEntry(
                    event="user_question_resolved",
                    caller=caller,
                    task_id=task_id,
                    machine_id=str(machine_id) if machine_id else None,
                    tool="ask_user",
                    decision=q_status.value,
                    ok=q_status == QuestionStatus.ANSWERED,
                    summary=f"Q: {question_txt[:100]} -> A: {(answer or q_status.value)[:120]}",
                )
            )
            if q_status == QuestionStatus.ANSWERED:
                return ToolOutcome(
                    ok=True,
                    text=f"User answered: {answer}",
                    effect="confirmed",
                    verified=True,
                )
            return ToolOutcome(
                ok=False,
                text=f"User did not answer ({q_status.value}). Proceed carefully or stop if blocked.",
                error=q_status.value,
            )

        if tool == "wait":
            secs = max(1, min(60, int(eff_args.get("seconds", 10))))
            reason = str(eff_args.get("reason") or "waiting for background work")
            await asyncio.sleep(secs)
            return ToolOutcome(
                ok=True,
                text=f"Waited {secs}s ({reason}). Now check state again.",
                effect="confirmed",
                verified=True,
            )

        if tool == "list_machines":
            rows = []
            for m in self._registry.list_configs():
                h = self._registry.get_health(m.id)
                rows.append(
                    {
                        "id": m.id,
                        "name": m.name,
                        "os": m.os,
                        "tier": m.tier,
                        "transport": m.transport,
                        "online": h.online if h else False,
                        "latency_ms": h.latency_ms if h else None,
                        "allow_shell": m.policy.allow_shell,
                        "allow_files": m.policy.allow_files,
                        "tags": m.tags,
                        "description": m.description,
                        "busy_by": self._registry.active_owner(m.id),
                    }
                )
            return ToolOutcome(ok=True, text=json.dumps({"machines": rows}, indent=2), raw=rows)

        assert machine is not None
        owner_label = task_id or f"caller:{caller}"
        eff_session = session_id or task_id or f"caller:{caller}"

        # 4. Dispatch under per-machine lease
        async with self._registry.acquire(machine.id, owner_label) as adapter:
            try:
                outcome = await self._dispatch(
                    adapter=adapter,
                    tool=tool,
                    arguments=eff_args,
                    session_id=eff_session,
                    allow_screenshots=allow_screenshots,
                )
            except (KeyError, ValueError, TypeError) as exc:
                outcome = ToolOutcome(
                    ok=False,
                    text=f"Invalid arguments for tool '{tool}': {exc}",
                    error=str(exc),
                )

            # Enrich stale window_id / foreground_unavailable errors with fresh live windows
            if _is_stale_window_or_fg_lock(outcome) and tool != "list_windows":
                try:
                    live_wins = await adapter.call_driver_tool("list_windows", {}, session_id=eff_session)
                    if live_wins.ok and live_wins.text:
                        summary_wins = _truncate_window_list(live_wins.text)
                        enriched = f"{outcome.text}\n\n[Live windows refreshed automatically]:\n{summary_wins}"
                        outcome = outcome.model_copy(update={"text": enriched})
                except Exception:
                    pass

        # 4b. Policy-safe background -> foreground auto-retry OUTSIDE the machine lease
        # Only for type_text / press_key when driver refuses with background_unavailable -> foreground
        if (
            tool in ("type_text", "press_key")
            and str(eff_args.get("delivery_mode") or "background").lower() == "background"
            and _needs_foreground_escalation(outcome)
        ):
            fg_args = {**eff_args, "delivery_mode": "foreground"}
            fg_decision, fg_denied = await self._evaluate_and_approve(
                tool=tool,
                arguments=fg_args,
                caller=caller,
                machine=machine,
                task_id=task_id,
                auto_approve=auto_approve,
            )
            if fg_denied is None and fg_decision is not None:
                async with self._registry.acquire(machine.id, owner_label) as adapter:
                    try:
                        retry_outcome = await self._dispatch(
                            adapter=adapter,
                            tool=tool,
                            arguments=fg_args,
                            session_id=eff_session,
                            allow_screenshots=allow_screenshots,
                        )
                    except (KeyError, ValueError, TypeError) as exc:
                        retry_outcome = ToolOutcome(
                            ok=False,
                            text=f"Invalid arguments for tool '{tool}': {exc}",
                            error=str(exc),
                        )
                eff_args = fg_args
                effective_decision = f"{fg_decision}(auto_fg_retry)"
                outcome = retry_outcome
                if outcome.ok and eff_args.get("pid") is not None and eff_args.get("window_id"):
                    try:
                        self._fg_key_windows.add(
                            (machine.id, int(eff_args["pid"]), str(eff_args["window_id"]), tool)
                        )
                    except (TypeError, ValueError):
                        pass

        # 5. Cache latest visual frame for Web UI (especially helpful for Tier 2 scoped live feed!)
        if outcome.screenshot_b64:
            await self._registry.update_frame(
                FrameSnapshot(
                    machine_id=machine.id,
                    image_b64=outcome.screenshot_b64,
                    mime=outcome.screenshot_mime,
                    source=tool,
                    window_title=str(eff_args.get("window_id") or ""),
                )
            )
            if not allow_screenshots:
                # Never leak image payloads into a text-only LLM conversation
                outcome = outcome.model_copy(update={"screenshot_b64": None})

        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        self._audit.record(
            AuditEntry(
                event="tool_executed",
                caller=caller,
                task_id=task_id,
                machine_id=machine.id,
                tool=tool,
                decision=effective_decision,
                ok=outcome.ok,
                effect=outcome.effect,
                duration_ms=duration_ms,
                summary=(outcome.error or outcome.text[:200]),
                details={"arguments": _redact_args(eff_args)},
            )
        )
        return outcome

    def _cache_browser_binding(
        self,
        *,
        machine_id: str,
        session_id: str,
        pid: int | None,
        window_id: str | None,
        target_id: str,
        tab_id: str,
    ) -> None:
        if pid is not None and window_id:
            self._browser_bindings[(machine_id, session_id, pid, str(window_id))] = (target_id, tab_id)
        self._active_browser[(machine_id, session_id)] = {
            "pid": pid,
            "window_id": str(window_id) if window_id else None,
            "target_id": target_id,
            "tab_id": tab_id,
        }

    async def _bind_browser_window(
        self,
        *,
        adapter,
        session_id: str,
        pid: int,
        window_id: str,
    ) -> tuple[str | None, str | None, ToolOutcome]:
        """Run cua-driver bind-only get_browser_state(pid, window_id) without include_screenshot."""
        bind_out = await adapter.call_driver_tool(
            "get_browser_state",
            {
                "pid": int(pid),
                "window_id": _window_id_to_int(window_id),
            },
            session_id=session_id,
        )
        if not bind_out.ok:
            return None, None, bind_out
        target_id, tab_id, _ = _extract_binding(bind_out)
        if target_id and tab_id:
            self._cache_browser_binding(
                machine_id=adapter.config.id,
                session_id=session_id,
                pid=int(pid),
                window_id=str(window_id),
                target_id=target_id,
                tab_id=tab_id,
            )
        return target_id, tab_id, bind_out

    async def _dispatch(
        self,
        *,
        adapter,
        tool: str,
        arguments: dict[str, Any],
        session_id: str,
        allow_screenshots: bool,
    ) -> ToolOutcome:
        if tool == "run_shell":
            if bool(arguments.get("background", False)):
                res = await adapter.run_shell_background(str(arguments["command"]))
            else:
                res = await adapter.run_shell(
                    str(arguments["command"]),
                    timeout_secs=int(arguments.get("timeout_secs", 60)),
                )
            payload = {
                "ok": res.ok,
                "returncode": res.returncode,
                "stdout": res.stdout[:16000],
                "stderr": res.stderr[:8000],
            }
            return ToolOutcome(
                ok=res.ok,
                text=json.dumps(payload, indent=2),
                effect="confirmed" if res.ok else "refused",
                verified=res.ok,
                raw=payload,
                error=None if res.ok else (res.stderr or f"exit code {res.returncode}"),
            )

        if tool == "read_file":
            try:
                content = await adapter.read_file(str(arguments["path"]))
                return ToolOutcome(ok=True, text=content[:32000], effect="confirmed", verified=True)
            except Exception as exc:
                return ToolOutcome(ok=False, text=str(exc), error=str(exc))

        if tool == "write_file":
            try:
                await adapter.write_file(str(arguments["path"]), str(arguments["content"]))
                return ToolOutcome(
                    ok=True,
                    text=f"Wrote {len(str(arguments['content']))} bytes to {arguments['path']}",
                    effect="confirmed",
                    verified=True,
                )
            except Exception as exc:
                return ToolOutcome(ok=False, text=str(exc), error=str(exc))

        if tool == "discover_agents":
            found: list[dict[str, Any]] = []
            if adapter.config.tier != 2 and adapter.config.policy.allow_shell:
                if adapter.config.os == "windows":
                    names_ps = ",".join(f"'{n}'" for n in KNOWN_CODING_AGENTS)
                    ps_cmd = (
                        f"$found = @(); foreach ($n in @({names_ps})) {{ "
                        f"$c = Get-Command $n -ErrorAction SilentlyContinue | Select-Object -First 1; "
                        f"if ($c) {{ $found += [pscustomobject]@{{ name=$n; path=$c.Source }} }} }}; "
                        f"if ($found.Count -eq 0) {{ '[]' }} else {{ $found | ConvertTo-Json -Compress }}"
                    )
                    res = await adapter.run_shell(ps_cmd, timeout_secs=20)
                    if res.ok and res.stdout.strip():
                        try:
                            parsed = json.loads(res.stdout.strip())
                            if isinstance(parsed, dict):
                                found = [parsed]
                            elif isinstance(parsed, list):
                                found = [x for x in parsed if isinstance(x, dict)]
                        except json.JSONDecodeError:
                            pass
                else:
                    sh_names = " ".join(KNOWN_CODING_AGENTS)
                    sh_cmd = (
                        f'for n in {sh_names}; do '
                        f'p=$(command -v "$n" 2>/dev/null || true); '
                        f'if [ -n "$p" ]; then printf "%s\\t%s\\n" "$n" "$p"; fi; done'
                    )
                    res = await adapter.run_shell(sh_cmd, timeout_secs=15)
                    if res.ok:
                        for line in res.stdout.splitlines():
                            if "\t" in line:
                                n, p = line.split("\t", 1)
                                found.append({"name": n.strip(), "path": p.strip()})
            win_out = await adapter.call_driver_tool("list_windows", {}, session_id=session_id)
            payload = {
                "machine": adapter.config.id,
                "os": adapter.config.os,
                "installed_agents": found,
                "open_windows_summary": (win_out.text or "")[:1000],
            }
            return ToolOutcome(
                ok=True,
                text=json.dumps(payload, indent=2),
                effect="confirmed",
                verified=True,
                raw=payload,
            )

        if tool == "list_windows":
            return await adapter.call_driver_tool("list_windows", {}, session_id=session_id)

        if tool == "launch_app":
            driver_args: dict[str, Any] = {}
            for explicit_key in ("bundle_id", "path", "launch_path", "name", "aumid", "additional_arguments", "urls"):
                if arguments.get(explicit_key):
                    driver_args[explicit_key] = arguments[explicit_key]
            app_val = str(arguments.get("app") or "").strip()
            if app_val and not any(k in driver_args for k in ("bundle_id", "path", "launch_path", "name", "aumid")):
                if adapter.config.os == "macos" and "." in app_val and "/" not in app_val and not app_val.lower().endswith(".app"):
                    driver_args["bundle_id"] = app_val
                elif "/" in app_val or "\\" in app_val:
                    driver_args["path"] = app_val
                else:
                    driver_args["name"] = app_val
            if not driver_args:
                return ToolOutcome(
                    ok=False,
                    text="launch_app requires 'app' (or 'name' / 'path' / 'bundle_id' / 'aumid' / 'urls')",
                    error="missing_app_argument",
                )
            out = await adapter.call_driver_tool("launch_app", driver_args, session_id=session_id)
            if not out.ok and adapter.config.os == "windows" and "not found" in (out.text or "").lower():
                hint = (
                    "\n[Windows launch_app hint: use executable names like 'wt.exe' (Windows Terminal), "
                    "'pwsh.exe', 'chrome.exe', 'msedge.exe', 'calc.exe', 'notepad.exe', or run "
                    "`Get-StartApps` via run_shell to find an AppUserModelID (`aumid`).]"
                )
                out = out.model_copy(update={"text": f"{out.text}{hint}"})
            return out

        if tool == "get_window_state":
            # Always capture screenshot on Tier 2 so the Web UI live preview updates even in text-only LLM mode
            want_shot = bool(arguments.get("include_screenshot", False)) or (
                adapter.config.tier == 2 and allow_screenshots
            )
            driver_args: dict[str, Any] = {
                "pid": int(arguments["pid"]),
                "window_id": str(arguments["window_id"]),
                "max_elements": int(arguments.get("max_elements", self._config.llm.default_max_elements)),
                "max_depth": int(arguments.get("max_depth", self._config.llm.default_max_depth)),
                "include_screenshot": want_shot,
            }
            query_str = str(arguments.get("query") or "").strip()
            if query_str:
                driver_args["query"] = query_str
            return await adapter.call_driver_tool("get_window_state", driver_args, session_id=session_id)

        if tool in ("click", "type_text", "scroll"):
            target = {
                "kind": "window",
                "pid": int(arguments["pid"]),
                "window_id": str(arguments["window_id"]),
            }
            delivery = str(arguments.get("delivery_mode", "background"))
            driver_args = {
                "target": target,
                "delivery_mode": delivery,
            }
            for k in ("element_token", "x", "y", "button", "count", "text", "direction", "amount"):
                if k in arguments and arguments[k] is not None:
                    driver_args[k] = arguments[k]
            if tool == "click" and "clicks" in arguments and arguments["clicks"] is not None and "count" not in driver_args:
                driver_args["count"] = int(arguments["clicks"])
            out = await adapter.call_driver_tool(tool, driver_args, session_id=session_id)
            if (
                tool == "type_text"
                and out.ok
                and not _needs_foreground_escalation(out)
                and bool(arguments.get("submit"))
            ):
                enter_out = await adapter.call_driver_tool(
                    "press_key",
                    {"target": target, "key": "enter", "delivery_mode": delivery},
                    session_id=session_id,
                )
                combined_text = f"{out.text}\n[submit=true -> press_key(enter): {enter_out.text}]"
                return out.model_copy(
                    update={
                        "ok": out.ok and enter_out.ok,
                        "text": combined_text,
                        "effect": enter_out.effect or out.effect,
                        "verified": enter_out.verified if enter_out.verified is not None else out.verified,
                    }
                )
            return out

        if tool == "press_key":
            key_spec = str(arguments["key"])
            target = {
                "kind": "window",
                "pid": int(arguments["pid"]),
                "window_id": str(arguments["window_id"]),
            }
            delivery = str(arguments.get("delivery_mode", "background"))
            if "+" in key_spec:
                keys = [k.strip() for k in key_spec.split("+") if k.strip()]
                return await adapter.call_driver_tool(
                    "hotkey",
                    {"target": target, "keys": keys, "delivery_mode": delivery},
                    session_id=session_id,
                )
            return await adapter.call_driver_tool(
                "press_key",
                {"target": target, "key": key_spec, "delivery_mode": delivery},
                session_id=session_id,
            )

        if tool == "invoke_menu":
            return await adapter.call_driver_tool(
                "invoke_menu",
                {
                    "pid": int(arguments["pid"]),
                    "window_id": str(arguments["window_id"]),
                    "path": list(arguments["path"]),
                },
                session_id=session_id,
            )

        if tool == "browser_prepare":
            profile_name = str(arguments.get("profile_name") or "").strip()
            profile_obj: dict[str, Any] = (
                {"mode": "isolated_named", "name": profile_name}
                if profile_name
                else {"mode": "isolated_new"}
            )
            prep_out = await adapter.call_driver_tool(
                "browser_prepare",
                {"allow_launch": True, "profile": profile_obj},
                session_id=session_id,
            )
            if not prep_out.ok:
                return prep_out

            sc = extract_structured_content(prep_out)
            prepared_pid = sc.get("prepared_pid")
            if prepared_pid is None:
                pm = re.search(r"prepared_pid[=:\s]+(\d+)|pid[=:\s]+(\d+)", prep_out.text or "", re.IGNORECASE)
                if pm:
                    prepared_pid = int(pm.group(1) or pm.group(2))
            if prepared_pid is None:
                return ToolOutcome(
                    ok=False,
                    text=f"browser_prepare succeeded but did not report prepared_pid: {prep_out.text}",
                    error="missing_prepared_pid",
                    raw=prep_out.raw,
                )
            prepared_pid = int(prepared_pid)

            # Step 2: Poll list_windows(pid) until cold-launched Chromium window materializes (up to 5s)
            window_id: str | None = None
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                win_out = await adapter.call_driver_tool(
                    "list_windows", {"pid": prepared_pid}, session_id=session_id
                )
                if win_out.ok:
                    window_id = _find_window_for_pid(win_out, prepared_pid)
                    if window_id:
                        break
                await asyncio.sleep(0.25)

            if not window_id:
                return ToolOutcome(
                    ok=False,
                    text=(
                        f"Isolated browser launched (pid={prepared_pid}) but no window appeared within 5s. "
                        f"Call `list_windows` and then `browser_state(pid={prepared_pid}, window_id=...)`."
                    ),
                    error="browser_window_timeout",
                    raw=prep_out.raw,
                )

            # Step 3: Bind window -> extract (target_id, tab_id)
            target_id, tab_id, bind_out = await self._bind_browser_window(
                adapter=adapter,
                session_id=session_id,
                pid=prepared_pid,
                window_id=window_id,
            )
            if not target_id or not tab_id:
                return bind_out if not bind_out.ok else ToolOutcome(
                    ok=False,
                    text=f"Could not extract target_id/tab_id after binding browser pid={prepared_pid}: {bind_out.text}",
                    error="browser_bind_incomplete",
                    raw=bind_out.raw,
                )

            # Step 4: Optional navigate + initial semantic_v2 snapshot
            url = str(arguments.get("url") or "").strip()
            if url:
                nav_out = await adapter.call_driver_tool(
                    "browser_navigate",
                    {"target_id": target_id, "tab_id": tab_id, "url": url},
                    session_id=session_id,
                )
                if not nav_out.ok:
                    return nav_out
                await asyncio.sleep(0.4)

            snap_out = _format_browser_snapshot(
                await adapter.call_driver_tool(
                    "get_browser_state",
                    {
                        "target_id": target_id,
                        "tab_id": tab_id,
                        "snapshot_format": "semantic_v2",
                        "include_screenshot": False,
                    },
                    session_id=session_id,
                )
            )
            header = json.dumps(
                {
                    "pid": prepared_pid,
                    "window_id": window_id,
                    "target_id": target_id,
                    "tab_id": tab_id,
                    "url": url or None,
                    "lifecycle": "isolated_browser_closes_when_task_ends",
                }
            )
            combined = f"[browser_prepare ready] {header}\n\n{snap_out.text}" if snap_out.ok else (
                f"[browser_prepare bound] {header}\n(initial snapshot note: {snap_out.text})"
            )
            return ToolOutcome(
                ok=True,
                text=combined,
                effect="confirmed",
                verified=True,
                raw={"binding": json.loads(header), "snapshot": snap_out.raw},
            )

        if tool == "browser_state":
            machine_id = adapter.config.id
            target_id = str(arguments.get("target_id") or "").strip()
            tab_id = str(arguments.get("tab_id") or "").strip()

            if not (target_id and tab_id):
                pid_raw = arguments.get("pid")
                wid_raw = str(arguments.get("window_id") or "").strip()
                if pid_raw is not None and wid_raw:
                    pid_int = int(pid_raw)
                    cached = self._browser_bindings.get((machine_id, session_id, pid_int, wid_raw))
                    if cached:
                        target_id, tab_id = cached
                    else:
                        bound_t, bound_tab, bind_out = await self._bind_browser_window(
                            adapter=adapter,
                            session_id=session_id,
                            pid=pid_int,
                            window_id=wid_raw,
                        )
                        if not bound_t or not bound_tab:
                            return bind_out
                        target_id, tab_id = bound_t, bound_tab
                else:
                    active = self._active_browser.get((machine_id, session_id))
                    if active:
                        target_id = target_id or str(active["target_id"])
                        tab_id = tab_id or str(active["tab_id"])

            if not (target_id and tab_id):
                return ToolOutcome(
                    ok=False,
                    text=(
                        "No live browser binding in this session. Call `browser_prepare(machine, url=...)` "
                        "first (or pass `pid` + `window_id` of an already-prepared browser window)."
                    ),
                    effect="refused",
                    error="no_browser_binding",
                )

            snap_args: dict[str, Any] = {
                "target_id": target_id,
                "tab_id": tab_id,
                "snapshot_format": "semantic_v2",
                "include_screenshot": bool(arguments.get("include_screenshot", False)) and allow_screenshots,
            }
            for opt_k in ("query", "scope_ref", "continuation"):
                if arguments.get(opt_k):
                    snap_args[opt_k] = str(arguments[opt_k])
            raw_snap = await adapter.call_driver_tool("get_browser_state", snap_args, session_id=session_id)
            return _format_browser_snapshot(raw_snap)

        if tool == "browser_act":
            machine_id = adapter.config.id
            action = str(arguments["action"])
            target_id = str(arguments.get("target_id") or "").strip()
            tab_id = str(arguments.get("tab_id") or "").strip()
            if not (target_id and tab_id):
                active = self._active_browser.get((machine_id, session_id))
                if active:
                    target_id = target_id or str(active["target_id"])
                    tab_id = tab_id or str(active["tab_id"])
            if not (target_id and tab_id):
                return ToolOutcome(
                    ok=False,
                    text=(
                        "No live browser binding in this session. Call `browser_prepare(machine, url=...)` "
                        "before `browser_act`."
                    ),
                    effect="refused",
                    error="no_browser_binding",
                )

            base_args: dict[str, Any] = {
                "target_id": target_id,
                "tab_id": tab_id,
            }
            if action == "navigate":
                base_args["url"] = str(arguments.get("url", ""))
                return await adapter.call_driver_tool("browser_navigate", base_args, session_id=session_id)
            if action == "click":
                base_args["ref"] = str(arguments.get("ref", ""))
                delivery = str(arguments.get("delivery_mode") or "background").lower()
                explicit_route = arguments.get("input_route")
                if explicit_route:
                    base_args["input_route"] = str(explicit_route)
                elif adapter.config.os == "linux" and delivery == "background":
                    # Linux Chromium CDP trusted input activates window and unconditionally refuses in background
                    base_args["input_route"] = "dom_event"
                if delivery != "background":
                    base_args["delivery_mode"] = delivery
                out = await adapter.call_driver_tool("browser_click", base_args, session_id=session_id)
                if (
                    not out.ok
                    and not explicit_route
                    and base_args.get("input_route") != "dom_event"
                    and "browser_input_trust_unavailable" in (out.text or "").lower()
                ):
                    base_args["input_route"] = "dom_event"
                    out = await adapter.call_driver_tool("browser_click", base_args, session_id=session_id)
                return out
            if action == "type":
                base_args["ref"] = str(arguments.get("ref", ""))
                base_args["text"] = str(arguments.get("text", ""))
                base_args["replace"] = bool(arguments.get("replace", True))
                return await adapter.call_driver_tool("browser_type", base_args, session_id=session_id)

        return ToolOutcome(ok=False, text=f"Unknown tool '{tool}'", error="unknown_tool")


def _redact_args(arguments: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for k, v in arguments.items():
        if k == "content" and isinstance(v, str) and len(v) > 300:
            safe[k] = f"<{len(v)} chars>"
        elif k == "text" and isinstance(v, str) and len(v) > 300:
            safe[k] = f"<{len(v)} chars>"
        else:
            safe[k] = v
    return safe
