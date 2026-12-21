"""Compact 14-tool fleet schema and unified policy-gated executor.

Shared by BOTH the DGX Spark GLM-5.3 agent loop and the Fleet MCP server for
on-device agents, ensuring identical policy enforcement, approvals, leases,
frame caching, and audit logging.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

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


def build_fleet_tool_definitions() -> list[dict[str, Any]]:
    """Return the compact 14-tool JSON schemas (MCP-compatible inputSchema format)."""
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
                "Launch an application on a target machine. Pass `app` (or `name` / `bundle_id` / `path`): "
                "on macOS e.g. 'com.apple.Calculator' or 'Calculator'; on Windows e.g. 'calc.exe' or 'Notepad'; "
                "on Linux an executable name or path."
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
                },
                "required": ["machine"],
            },
        },
        {
            "name": "get_window_state",
            "description": (
                "Inspect a window's accessibility tree (with element_token handles) and optionally a screenshot. "
                "Prefer include_screenshot=false first to save tokens and keep execution fast."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "pid": {"type": "integer", "description": "Process ID from list_windows"},
                    "window_id": {"type": "string", "description": "Window ID from list_windows"},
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
                "Pass element_token or x,y to focus the field first."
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
                "Run a shell command on a Tier 1 machine (Computer-Use 2.0: prefer shell over GUI when faster). "
                "Forbidden on Tier 2 sensitive machines."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "command": {"type": "string"},
                    "timeout_secs": {"type": "integer", "default": 60},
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
            "name": "browser_state",
            "description": "Read structured semantic DOM state (refs like p2:0) of a bound Chromium tab over CDP.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "machine": {"type": "string"},
                    "target_id": {"type": "string"},
                    "tab_id": {"type": "string"},
                    "include_screenshot": {"type": "boolean", "default": False},
                },
                "required": ["machine", "target_id", "tab_id"],
            },
        },
        {
            "name": "browser_act",
            "description": "Perform a typed CDP browser action (navigate, click, type) on a Chromium tab.",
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
                },
                "required": ["machine", "action", "target_id", "tab_id"],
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
        machine_id = arguments.get("machine")
        machine = self._registry.get_config(str(machine_id)) if machine_id else None

        # 1. Policy check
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
            return ToolOutcome(ok=False, text=f"POLICY DENIED: {decision.reason}", error=decision.reason)

        # 2. Human-in-the-loop approval gate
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
                    return ToolOutcome(ok=False, text=msg, error=msg)
                effective_decision = approval_status.value

        # 3. Fleet discovery / local wait / ask_user (no machine lock needed)
        if tool == "ask_user":
            if self._questions is None:
                return ToolOutcome(
                    ok=False,
                    text="Interactive user questions are unavailable in this runtime; proceed with best judgment.",
                    error="question_broker_unavailable",
                )
            question_txt = str(arguments.get("question") or "").strip()
            if not question_txt:
                return ToolOutcome(ok=False, text="ask_user requires a non-empty 'question'", error="missing_question")
            raw_opts = arguments.get("options")
            opts = [str(o) for o in raw_opts if str(o).strip()][:6] if isinstance(raw_opts, list) else []
            q_status, answer = await self._questions.ask(
                task_id=task_id,
                caller=caller,
                machine_id=str(machine_id) if machine_id else None,
                question=question_txt,
                context=str(arguments.get("context") or ""),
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
            secs = max(1, min(60, int(arguments.get("seconds", 10))))
            reason = str(arguments.get("reason") or "waiting for background work")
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

        # 4. Dispatch under per-machine lease
        async with self._registry.acquire(machine.id, owner_label) as adapter:
            try:
                outcome = await self._dispatch(
                    adapter=adapter,
                    tool=tool,
                    arguments=arguments,
                    session_id=session_id or task_id,
                    allow_screenshots=allow_screenshots,
                )
            except (KeyError, ValueError, TypeError) as exc:
                outcome = ToolOutcome(
                    ok=False,
                    text=f"Invalid arguments for tool '{tool}': {exc}",
                    error=str(exc),
                )

        # 5. Cache latest visual frame for Web UI (especially helpful for Tier 2 scoped live feed!)
        if outcome.screenshot_b64:
            await self._registry.update_frame(
                FrameSnapshot(
                    machine_id=machine.id,
                    image_b64=outcome.screenshot_b64,
                    mime=outcome.screenshot_mime,
                    source=tool,
                    window_title=str(arguments.get("window_id") or ""),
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
                details={"arguments": _redact_args(arguments)},
            )
        )
        return outcome

    async def _dispatch(
        self,
        *,
        adapter,
        tool: str,
        arguments: dict[str, Any],
        session_id: str | None,
        allow_screenshots: bool,
    ) -> ToolOutcome:
        if tool == "run_shell":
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
                    text="launch_app requires 'app' (or 'name' / 'path' / 'bundle_id' / 'aumid')",
                    error="missing_app_argument",
                )
            return await adapter.call_driver_tool("launch_app", driver_args, session_id=session_id)

        if tool == "get_window_state":
            # Always capture screenshot on Tier 2 so the Web UI live preview updates even in text-only LLM mode
            want_shot = bool(arguments.get("include_screenshot", False)) or (
                adapter.config.tier == 2 and allow_screenshots
            )
            driver_args = {
                "pid": int(arguments["pid"]),
                "window_id": str(arguments["window_id"]),
                "max_elements": int(arguments.get("max_elements", self._config.llm.default_max_elements)),
                "max_depth": int(arguments.get("max_depth", self._config.llm.default_max_depth)),
                "include_screenshot": want_shot,
            }
            return await adapter.call_driver_tool("get_window_state", driver_args, session_id=session_id)

        if tool in ("click", "type_text", "scroll"):
            target = {
                "kind": "window",
                "pid": int(arguments["pid"]),
                "window_id": str(arguments["window_id"]),
            }
            driver_args = {
                "target": target,
                "delivery_mode": str(arguments.get("delivery_mode", "background")),
            }
            for k in ("element_token", "x", "y", "button", "count", "text", "direction", "amount"):
                if k in arguments and arguments[k] is not None:
                    driver_args[k] = arguments[k]
            if tool == "click" and "clicks" in arguments and arguments["clicks"] is not None and "count" not in driver_args:
                driver_args["count"] = int(arguments["clicks"])
            return await adapter.call_driver_tool(tool, driver_args, session_id=session_id)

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

        if tool == "browser_state":
            return await adapter.call_driver_tool(
                "get_browser_state",
                {
                    "target_id": str(arguments["target_id"]),
                    "tab_id": str(arguments["tab_id"]),
                    "snapshot_format": "semantic_v2",
                    "include_screenshot": bool(arguments.get("include_screenshot", False)) and allow_screenshots,
                },
                session_id=session_id,
            )

        if tool == "browser_act":
            action = str(arguments["action"])
            base_args: dict[str, Any] = {
                "target_id": str(arguments["target_id"]),
                "tab_id": str(arguments["tab_id"]),
            }
            if action == "navigate":
                base_args["url"] = str(arguments.get("url", ""))
                return await adapter.call_driver_tool("browser_navigate", base_args, session_id=session_id)
            if action == "click":
                base_args["ref"] = str(arguments.get("ref", ""))
                return await adapter.call_driver_tool("browser_click", base_args, session_id=session_id)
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
