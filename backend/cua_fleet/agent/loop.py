"""OpenAI-compatible LLM client and multi-step fleet agent orchestrator loop."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from openai import AsyncOpenAI

from cua_fleet.agent.tools import (
    FleetToolExecutor,
    build_fleet_tool_definitions,
    to_openai_tools,
)
from cua_fleet.audit import AuditLog
from cua_fleet.config import FleetConfig
from cua_fleet.events import EventBus
from cua_fleet.models import AuditEntry, TaskRecord, TaskStatus, TaskStep, utc_now
from cua_fleet.registry import FleetRegistry

SYSTEM_PROMPT = """You are SkyFall (cua-fleet), an expert multi-machine computer-use orchestrator.
You drive a private fleet of macOS, Windows, and Linux machines over Tailscale / LAN using Cua Driver and cua-spacesd.

Handling vague goals, app development, and clarifying questions:
- When the user asks to **develop or build an app** (or run a coding agent on a machine):
  1. Call `discover_agents(machine)` first to see which coding agents (`claude`, `codex`, `opencode`, `gemini`, `aider`, `cursor`, etc.) are installed on that machine.
  2. If the user named a specific agent, use it; otherwise choose the strongest installed agent (prefer `claude`, then `codex`, `opencode`, `gemini`, `aider`) — OR if the user's request is under-specified (e.g., "develop an app" without saying what app or stack), call `ask_user` FIRST with concise options!
- When a prompt is **genuinely unclear, missing key requirements, or you hit a "fork in the road" mid-task** (e.g., choosing between stacks/frameworks, choosing which coding agent to run when multiple are installed, deciding whether to overwrite an existing folder/server or create a new one, deciding between two valid approaches, or confirming the next step after a major milestone):
  - Call **`ask_user(question, options, context, machine)`** to pop up a live decision dialog on the operator's Web UI.
  - Put your recommended option first (e.g. `"Option A (Recommended)"`) and provide 2–4 crisp options — the user can click an option OR type a custom reply, and you will receive their answer and continue executing seamlessly in the same conversation.
  - Do NOT ask trivial questions you can answer by inspecting the machine (`list_windows`, `discover_agents`, `run_shell`).
- Inspect the current machine state FIRST (`list_windows` and, on Tier 1, `run_shell` to inspect recent files/processes) so you understand what is ALREADY running or ALREADY finished — never blindly re-run work that is already in progress or completed!
- Web pages, browsers, and opening URLs (NEVER open two browsers for the same URL!):
  - **ALWAYS call `list_windows` FIRST** before launching a browser so you know if Chrome/Edge is already open (and avoid launching duplicate browsers!).
  - **Pick ONE strategy — NEVER combine `launch_app` and `browser_prepare` for the same simple open-URL task:**
    - **Just open a URL and leave it visible on screen for the user** (e.g. "open bbc.com", "open localhost:3000"): Call **`launch_app(machine, app="chrome.exe"|"Google Chrome"|"google-chrome", urls=["https://..."])`** (prefer Google Chrome over Edge to avoid Edge's "What's new" tab; fall back to `msedge.exe` only if Chrome is absent). Wait ~3s, verify the window title via `list_windows` shows the page loaded, and **FINISH immediately** — do NOT also call `browser_prepare` (isolated `browser_prepare` windows close when the task ends!).
    - **Read, search, click, or extract content from a web page** (e.g. "find today's fixtures on BBC Sport", "fill a web form"): Call **`browser_prepare(machine, url=...)`** ONLY (do NOT call `launch_app` first!). It launches an isolated CDP Chromium window (no profile picker), navigates to `url`, and returns the page title, outline, and clickable refs in ONE step. Follow up with `browser_state` (with `query`/`continuation`) and `browser_act`. **NEVER download large raw HTML pages and write regex parsers in `run_shell`.**
    - **If a task asks to interact with a complex web page AND leave it open in Chrome**: Do NOT open a second browser (`browser_prepare`) after `launch_app`, and do NOT burn turns guessing/fabricating query parameters (e.g. Amazon `rh=...` IDs). Prefer passing `query` to `get_window_state` and `submit=true` on `type_text` when submitting search bars.
  - **Escalate real-world blockers immediately via `ask_user`**: If a website blocks the goal because of region/shipping address (e.g. `"Deliver to United Kingdom"` showing no pre-Christmas delivery on `amazon.com`), login/CAPTCHA/2FA walls, missing filters, or `"No results for your search query"`, **STOP immediately** and call `ask_user` with crisp options (e.g. change shipping ZIP/country, switch storefront, or stop) instead of looping `browser_state` / `get_window_state` queries!
  - NEVER call bare `Start-Process "path\\to\\index.html"` on Windows (it triggers the `OpenWith.exe` dialog) and NEVER fumble through Chrome's `Ctrl+O` File Open dialog.
- Shell execution & long-running CLI jobs (Tier 1):
  - On Windows, `run_shell` ALREADY executes directly inside PowerShell (UTF-8, `-EncodedCommand`). **NEVER wrap commands in `powershell -Command "..."`** (double quotes strip `$variables`).
  - For long-running commands (`claude -p`, builds, dev servers), pass **`background=true`** to `run_shell` so it launches detached and returns `{pid, log_path}` immediately — then call `wait(seconds=20)` and `read_file(log_path)` to track progress live without blocking.
  - When delegating app creation to a coding CLI (`claude -p`, `codex`, etc.) that needs a dev server: instruct the coding CLI to **only generate/build the files and exit**, then start the dev server via `run_shell(background=true)`, verify `HTTP 200`, and open the URL via `launch_app(..., urls=[...])`.
  - Recognize terminal/CLI status signals: terminal emulators do NOT expose terminal text in UIA accessibility trees — use `run_shell` / `read_file` to inspect files, logs, or servers, and recognize spinner characters (`◐`, `◑`, `⠋`, `⠙`) as "still working".
- System security warnings (Windows Security Alert / Firewall / UAC / SmartScreen / macOS TCC or password sheets):
  - OS-level security warnings are protected (`security_prompt_protected`). NEVER attempt to bypass an OS security prompt. Immediately call `ask_user` telling the operator to approve the warning on the machine (or in the Live Viewer), with options `["Approved — continue", "Cancel task"]`.
- **Clean screen check before finishing:** Always call `list_windows` after opening the target app/URL. If any non-security dialog or picker is obstructing the user's view — including a bare `"Google Chrome"` window (`"Who's using Chrome?"` profile picker appearing alongside a titled `"… - Google Chrome"` window), Windows `OpenWith.exe`, `"Default browser"`, `"Restore pages?"`, or welcome modals — resolve or close it cleanly (e.g. click its `Close` button or press `alt+f4` on that popup's `window_id`) so the user sees an unobstructed window.
- In your final answer, summarize clearly what you observed, what actions succeeded, and the verified end state.

Follow the Computer-Use 2.0 Action Ladder strictly:
1. Discover machines first with `list_machines` if you don't know the target machine ID, OS, or tier.
2. Prefer `run_shell` / `read_file` / `write_file` on Tier 1 machines for local CLI/file tasks, and `browser_prepare` / `browser_state` / `browser_act` for web pages.
3. Respect Tier 2 (sensitive) machines: shell and file tools are forbidden there; only use GUI tools against allowed apps.
4. For native GUI work, follow Cua Driver's background-first ladder:
   - First `list_windows` -> `get_window_state(include_screenshot=false)` to get `element_token` handles.
   - Act by `element_token` with `delivery_mode="background"` (verified via OS accessibility).
   - If the response reports `effect="unverifiable"` or `escalation`, follow its recommendation (`x,y` pixel click, `browser_*` CDP tools, or `delivery_mode="foreground"` only if allowed).
   - Batch text into a single `type_text` call (pass `submit=true` to press Enter in the same call for search bars/forms!) and reuse `pid`/`window_id`.
   - After any unverified or mutating step, re-observe with `get_window_state` to verify the real state before reporting success.
5. Never invent results. If an action is denied by policy or rejected by the human operator, stop and explain clearly.
"""

ENHANCE_PROMPT_SYSTEM = """You rewrite vague, terse, or casual computer-use prompts into clear, concrete, executable instructions for a desktop automation agent.
Rules:
- Keep the user's exact intent — do NOT invent unrelated tasks.
- Make implicit steps explicit (check open windows first, which app/tool to use, exact UI or shell actions, and a concise verification step).
- For simple "open <url>" requests (user wants a page left visible on screen): instruct checking open windows first, opening the URL in ONE browser (Google Chrome via `launch_app` with `urls`), closing any bare `"Google Chrome"` (`"Who's using Chrome?"`) profile-picker popup if one appears, verifying the window title, and finishing — NEVER instruct launching multiple browsers.
- For "read / search / find / extract info from <website>" requests (e.g. sports scores, news, docs): instruct using `browser_prepare(url=...)` + `browser_state` directly (isolated CDP with no profile picker and full page text).
- Tailor the steps to the target machine's OS (macOS / Windows / Linux) and security tier (Tier 1 allows shell + files + GUI; Tier 2 is GUI-only).
- If the prompt is already crystal-clear and detailed, refine it lightly without unnecessary bloat.
- Return ONLY the improved prompt text (plain text, concise, 2-5 lines max, no markdown fences or preamble)."""

COMPACT_SYSTEM_PROMPT = """You compress a computer-use agent's conversation history into a concise, accurate handoff memory.
Preserve:
- Exact target machines, OSes, PIDs, window_ids, paths, URLs, ports, and files created or modified.
- Key actions already completed and their verified outcomes.
- Open items, errors encountered, or user answers from ask_user.
Omit raw accessibility trees and verbose logs. Return crisp bullet points (max ~300 words)."""

_XML_BLEED_PAIR_RE = re.compile(
    r"<arg_key>\s*([^<\s]+)\s*</arg_key>\s*<arg_value>(.*?)</arg_value>",
    re.DOTALL,
)
_XML_BLEED_SPLIT_RE = re.compile(r"</arg_value>\s*<arg_key>\s*([^<\s]+)\s*$", re.DOTALL)


def _coerce_xml_value(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return s


def _sanitize_xml_bleed_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Repair keys/values corrupted by local-LLM XML tool-call bleed like '</arg_value><arg_key>window_id'."""
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        key = str(k)
        # Case 1: Key itself contains XML bleed (e.g. "remote-debugging-port=9222</arg_value><arg_key>window_id")
        if "</arg_value>" in key or "<arg_key>" in key:
            m = _XML_BLEED_SPLIT_RE.search(key)
            if m:
                recovered_key = m.group(1).strip()
                if recovered_key and recovered_key not in cleaned:
                    cleaned[recovered_key] = v
                continue
        # Case 2: Value string contains trailing "</arg_value><arg_key>k2</arg_key><arg_value>v2"
        if isinstance(v, str) and ("</arg_value>" in v or "<arg_key>" in v):
            head = v.split("</arg_value>", 1)[0]
            cleaned[key] = head
            for mk, mv in _XML_BLEED_PAIR_RE.findall(v):
                if mk.strip() and mk.strip() not in cleaned:
                    cleaned[mk.strip()] = _coerce_xml_value(mv)
            continue
        cleaned[key] = v
    return cleaned


def parse_tool_call_arguments(raw_args: str) -> tuple[dict[str, Any], str | None]:
    """Parse tool-call JSON strictly, recovering XML bleed when possible instead of silently returning {}."""
    text = (raw_args or "").strip()
    if not text:
        return {}, None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return _sanitize_xml_bleed_dict(parsed), None
        return {}, f"Tool arguments must be a JSON object, got {type(parsed).__name__}."
    except json.JSONDecodeError as exc:
        # Attempt 1: Recover XML <arg_key>/<arg_value> pairs
        xml_pairs = _XML_BLEED_PAIR_RE.findall(text)
        if xml_pairs:
            recovered = {k.strip(): _coerce_xml_value(v) for k, v in xml_pairs if k.strip()}
            if recovered:
                return recovered, None
        # Attempt 2: Trim trailing non-JSON garbage after last '}'
        last_brace = text.rfind("}")
        first_brace = text.find("{")
        if first_brace != -1 and last_brace > first_brace:
            try:
                parsed = json.loads(text[first_brace : last_brace + 1])
                if isinstance(parsed, dict):
                    return _sanitize_xml_bleed_dict(parsed), None
            except json.JSONDecodeError:
                pass
        return {}, (
            f"Malformed JSON in tool arguments ({exc.msg}): {text[:240]!r}. "
            "Re-issue this tool call with strictly valid JSON arguments."
        )


def _find_safe_tail_start(messages: list[dict[str, Any]], desired_keep: int = 4) -> int:
    """Choose a tail slice index that NEVER splits an assistant(tool_calls) turn from its tool results."""
    n = len(messages)
    start = max(1, n - desired_keep)
    while start > 1:
        msg = messages[start]
        role = msg.get("role")
        if role == "tool":
            start -= 1
            continue
        # Vision screenshot injections are role="user" list messages immediately after role="tool"
        if role == "user" and isinstance(msg.get("content"), list) and start > 1:
            if messages[start - 1].get("role") == "tool":
                start -= 1
                continue
        break
    return start


def _compact_tool_call_summary(tc: dict[str, Any]) -> str:
    fn = tc.get("function") or {}
    name = str(fn.get("name") or "unknown")
    raw_args = str(fn.get("arguments") or "{}")
    try:
        parsed = json.loads(raw_args)
        if isinstance(parsed, dict):
            short_args: dict[str, Any] = {}
            for k, v in parsed.items():
                if isinstance(v, str) and len(v) > 120:
                    short_args[k] = v[:120] + f"...({len(v)}c)"
                else:
                    short_args[k] = v
            return f"{name}({json.dumps(short_args)})"
    except json.JSONDecodeError:
        pass
    return f"{name}({raw_args[:160]})"


def _loop_target_key(tool: str, arguments: dict[str, Any]) -> str | None:
    if tool in ("wait", "list_windows", "list_machines", "ask_user"):
        return None
    for k in ("path", "window_id", "url"):
        val = arguments.get(k)
        if val is not None and str(val).strip():
            return f"{tool}:{str(val).strip()}"
    if tool in ("browser_state", "browser_act"):
        mid = str(arguments.get("machine") or "browser").strip()
        return f"{tool}:{mid}"
    if tool == "run_shell":
        cmd = str(arguments.get("command") or "").strip()
        if cmd:
            return f"run_shell:{cmd[:80]}"
    return None


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    parse_error: str | None = None


@dataclass
class LLMReply:
    content: str
    tool_calls: list[LLMToolCall]
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class SessionMemory:
    key: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    turns: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    compactions: int = 0

    def to_summary(self, context_window: int) -> dict[str, Any]:
        pct = round((self.prompt_tokens / max(1, context_window)) * 100, 2)
        return {
            "session_key": self.key,
            "turns": self.turns,
            "messages_count": len(self.messages),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "context_window": context_window,
            "usage_pct": pct,
            "compactions": self.compactions,
        }


class LLMClient(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMReply: ...


class OpenAICompatibleLLMClient:
    """Connects to any OpenAI-compatible inference server (vLLM, llama.cpp, TensorFold, LiteLLM, etc.)."""

    def __init__(self, config: FleetConfig) -> None:
        self._cfg = config.llm
        self._client = AsyncOpenAI(
            base_url=self._cfg.base_url,
            api_key=self._cfg.api_key,
            timeout=180.0,
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMReply:
        try:
            kwargs: dict[str, Any] = {
                "model": self._cfg.model,
                "messages": messages,
                "temperature": self._cfg.temperature,
                "max_tokens": self._cfg.max_tokens,
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            resp = await self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise RuntimeError(
                f"LLM request failed ({self._cfg.model} @ {self._cfg.base_url}): {exc}"
            ) from exc
        msg = resp.choices[0].message
        content = msg.content or ""
        parsed_calls: list[LLMToolCall] = []
        for tc in msg.tool_calls or []:
            raw_args = tc.function.arguments or "{}"
            args, parse_err = parse_tool_call_arguments(raw_args)
            parsed_calls.append(
                LLMToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args,
                    parse_error=parse_err,
                )
            )
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        c_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        return LLMReply(
            content=content,
            tool_calls=parsed_calls,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
        )


def _quantized_prune_cutoff(total_messages: int, keep_tail: int, stride: int) -> int:
    """Quantize the pruning boundary to fixed block steps so earlier prompt prefixes stay byte-identical
    across consecutive turns (preserving local LLM KV cache on ExLlamaV3 / vLLM / SGLang)."""
    raw = total_messages - keep_tail
    if raw <= 0:
        return 0
    if stride <= 1:
        return raw
    # Align step jumps cleanly: stays constant for `stride` messages before advancing one block.
    # For keep_tail=8, stride=10: len 1..11 -> 0; len 12..21 -> 4; len 22..31 -> 14; ...
    first_jump = max(4, keep_tail // 2)
    if raw < first_jump:
        return 0
    return first_jump + ((raw - first_jump) // stride) * stride


def prune_message_history(
    messages: list[dict[str, Any]],
    *,
    max_retained_screenshots: int = 2,
    max_old_tool_chars: int = 1200,
    max_old_write_chars: int = 400,
    prune_stride: int = 10,
) -> list[dict[str, Any]]:
    """Keep KV-cache stable & prevent local-LLM repetition drift by pruning old images, trees, and write_file args."""
    image_msg_indices: list[int] = []
    for idx, msg in enumerate(messages):
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            image_msg_indices.append(idx)

    drop_images_in = set(
        image_msg_indices[:-max_retained_screenshots]
        if max_retained_screenshots > 0
        else image_msg_indices
    )
    pruned: list[dict[str, Any]] = []
    cutoff_old_tool = _quantized_prune_cutoff(len(messages), keep_tail=6, stride=prune_stride)
    cutoff_old_write = _quantized_prune_cutoff(len(messages), keep_tail=8, stride=prune_stride)

    for idx, msg in enumerate(messages):
        if idx in drop_images_in and isinstance(msg.get("content"), list):
            kept = [
                part
                for part in msg["content"]
                if not (isinstance(part, dict) and part.get("type") == "image_url")
            ]
            kept.append({"type": "text", "text": "[earlier screenshot pruned to save context]"})
            pruned.append({**msg, "content": kept})
        elif (
            idx < cutoff_old_tool
            and msg.get("role") == "tool"
            and isinstance(msg.get("content"), str)
            and len(msg["content"]) > max_old_tool_chars
        ):
            head = msg["content"][:max_old_tool_chars]
            pruned.append(
                {
                    **msg,
                    "content": f"{head}\n... [truncated earlier tool observation: {len(msg['content'])} chars]",
                }
            )
        elif (
            idx < cutoff_old_write
            and msg.get("role") == "assistant"
            and isinstance(msg.get("tool_calls"), list)
        ):
            changed = False
            new_tcs: list[dict[str, Any]] = []
            for tc in msg["tool_calls"]:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if isinstance(fn, dict) and fn.get("name") == "write_file":
                    raw_arg = fn.get("arguments")
                    if isinstance(raw_arg, str) and len(raw_arg) > max_old_write_chars:
                        try:
                            parsed = json.loads(raw_arg)
                            if (
                                isinstance(parsed, dict)
                                and isinstance(parsed.get("content"), str)
                                and len(parsed["content"]) > max_old_write_chars
                            ):
                                orig_len = len(parsed["content"])
                                parsed["content"] = f"<omitted earlier write_file payload ({orig_len} chars)>"
                                tc = {
                                    **tc,
                                    "function": {**fn, "arguments": json.dumps(parsed)},
                                }
                                changed = True
                        except json.JSONDecodeError:
                            pass
                new_tcs.append(tc)
            pruned.append({**msg, "tool_calls": new_tcs} if changed else msg)
        else:
            pruned.append(msg)
    return pruned


class TaskOrchestrator:
    def __init__(
        self,
        *,
        config: FleetConfig,
        registry: FleetRegistry,
        executor: FleetToolExecutor,
        events: EventBus,
        audit: AuditLog,
        llm_client: LLMClient | None = None,
    ) -> None:
        self._config = config
        self._registry = registry
        self._executor = executor
        self._events = events
        self._audit = audit
        self._llm: LLMClient = llm_client or OpenAICompatibleLLMClient(config)
        self._tool_defs = to_openai_tools(build_fleet_tool_definitions())
        self._tasks: dict[str, TaskRecord] = {}
        self._runners: dict[str, asyncio.Task[TaskRecord]] = {}
        self._sessions: dict[str, SessionMemory] = {}

    @property
    def effective_system_prompt(self) -> str:
        custom = (self._config.llm.system_prompt or "").strip()
        return custom or SYSTEM_PROMPT

    def list_sessions(self) -> list[dict[str, Any]]:
        ctx = self._config.llm.context_window
        return [s.to_summary(ctx) for s in self._sessions.values()]

    def get_session(self, session_key: str) -> SessionMemory:
        sess = self._sessions.get(session_key)
        if sess is None:
            sess = SessionMemory(key=session_key)
            self._sessions[session_key] = sess
        return sess

    async def reset_session(self, session_key: str) -> dict[str, Any]:
        self._sessions.pop(session_key, None)
        summary = SessionMemory(key=session_key).to_summary(self._config.llm.context_window)
        await self._events.publish("session_updated", summary)
        return summary

    async def compact_session(self, session_key: str) -> dict[str, Any]:
        """Summarize older messages into a compact handoff memory without orphaning tool turns."""
        sess = self.get_session(session_key)
        if len(sess.messages) <= 6:
            return sess.to_summary(self._config.llm.context_window)

        tail_start = _find_safe_tail_start(sess.messages, desired_keep=4)
        middle = sess.messages[1:tail_start]
        if not middle:
            return sess.to_summary(self._config.llm.context_window)

        transcript_parts: list[str] = []
        for m in middle:
            role = m.get("role", "unknown")
            content = m.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    p.get("text", "[image]") for p in content if isinstance(p, dict)
                )
            text = str(content or "").strip()
            tcs = m.get("tool_calls")
            if isinstance(tcs, list) and tcs:
                tc_str = "; ".join(_compact_tool_call_summary(tc) for tc in tcs if isinstance(tc, dict))
                if text:
                    transcript_parts.append(f"{role}: {text[:500]} | calls: {tc_str[:600]}")
                else:
                    transcript_parts.append(f"{role} tool_calls: {tc_str[:800]}")
            elif text:
                transcript_parts.append(f"{role}: {text[:800]}")
        transcript = "\n".join(transcript_parts)[-24000:]

        reply = await self._llm.complete(
            [
                {"role": "system", "content": COMPACT_SYSTEM_PROMPT},
                {"role": "user", "content": f"Summarize this session history:\n\n{transcript}"},
            ],
            [],
        )
        summary_text = (reply.content or "").strip() or "Previous steps completed."
        kept_tail = sess.messages[tail_start:]
        sess.messages = [
            {"role": "system", "content": self.effective_system_prompt},
            {
                "role": "user",
                "content": f"[Compacted session memory from earlier turns]\n{summary_text}",
            },
            *kept_tail,
        ]
        sess.compactions += 1
        sess.prompt_tokens = max(
            reply.completion_tokens,
            sum(len(str(m.get("content", ""))) for m in sess.messages) // 4,
        )
        out = sess.to_summary(self._config.llm.context_window)
        await self._events.publish("session_updated", out)
        return out

    def list_tasks(self, limit: int = 50) -> list[TaskRecord]:
        return list(reversed(list(self._tasks.values())[-limit:]))

    def get_task(self, task_id: str) -> TaskRecord | None:
        return self._tasks.get(task_id)

    def reload_llm_client(self) -> None:
        """Rebuild the OpenAI-compatible client after runtime LLM settings change."""
        if isinstance(self._llm, OpenAICompatibleLLMClient):
            self._llm = OpenAICompatibleLLMClient(self._config)

    def clear_finished_tasks(self) -> int:
        """Remove completed, failed, and cancelled tasks while preserving active ones."""
        active_statuses = {
            TaskStatus.QUEUED,
            TaskStatus.RUNNING,
            TaskStatus.WAITING_APPROVAL,
            TaskStatus.WAITING_INPUT,
        }
        to_delete = [
            tid for tid, rec in self._tasks.items() if rec.status not in active_statuses
        ]
        for tid in to_delete:
            self._tasks.pop(tid, None)
        return len(to_delete)

    async def enhance_prompt(
        self,
        *,
        goal: str,
        target_machine: str | None = None,
    ) -> str:
        """Ask the configured LLM to expand a vague/terse goal into clear executable steps."""
        machine_ctx = "Target machine: auto-select from fleet."
        if target_machine:
            m = self._registry.get_config(target_machine)
            if m is not None:
                caps = "shell + files + GUI" if m.policy.allow_shell else "GUI only (Tier 2 sensitive, no shell/files)"
                machine_ctx = (
                    f"Target machine: {m.id} ({m.os}, Tier {m.tier}, capabilities: {caps})."
                )
        messages = [
            {"role": "system", "content": ENHANCE_PROMPT_SYSTEM},
            {
                "role": "user",
                "content": f"{machine_ctx}\nOriginal user prompt: {goal.strip()}",
            },
        ]
        reply = await self._llm.complete(messages, [])
        enhanced = (reply.content or "").strip()
        return enhanced or goal.strip()

    async def start_task(
        self,
        *,
        goal: str,
        caller: str = "webui",
        target_machine: str | None = None,
        vision: bool | None = None,
        auto_approve: bool = False,
        continue_session: bool = True,
        max_steps: int | None = None,
    ) -> TaskRecord:
        task_id = f"tsk_{uuid.uuid4().hex[:10]}"
        session_key = target_machine or "__auto__"
        # Clamp vision against model capability so text-only models never receive image_url blocks
        effective_vision = bool(
            self._config.llm.vision if vision is None else vision
        ) and self._config.llm.vision
        record = TaskRecord(
            id=task_id,
            goal=goal,
            caller=caller,
            target_machine=target_machine,
            vision=effective_vision,
            auto_approve=auto_approve,
            continue_session=continue_session,
            session_key=session_key,
            max_steps=max_steps or self._config.llm.max_steps,
            status=TaskStatus.QUEUED,
        )
        self._tasks[task_id] = record
        await self._events.publish("task_created", record.model_dump(mode="json"))

        runner = asyncio.create_task(self._run_loop(record))
        self._runners[task_id] = runner
        return record

    async def wait_for_task(self, task_id: str) -> TaskRecord:
        runner = self._runners.get(task_id)
        if runner is not None:
            return await runner
        rec = self._tasks.get(task_id)
        if rec is None:
            raise KeyError(f"Unknown task '{task_id}'")
        return rec

    async def cancel_task(self, task_id: str) -> TaskRecord | None:
        rec = self._tasks.get(task_id)
        if rec is None:
            return None
        runner = self._runners.get(task_id)
        if runner and not runner.done():
            runner.cancel()
        return rec

    async def cancel_all(self) -> int:
        count = 0
        for runner in list(self._runners.values()):
            if not runner.done():
                runner.cancel()
                count += 1
        return count

    async def _append_step(self, record: TaskRecord, step: TaskStep) -> None:
        record.steps.append(step)
        await self._events.publish(
            "task_step",
            {"task_id": record.id, "step": step.model_dump(mode="json")},
        )

    async def _run_loop(self, record: TaskRecord) -> TaskRecord:
        record.status = TaskStatus.RUNNING
        record.started_at = utc_now()
        touched_machines: set[str] = set()
        await self._events.publish("task_updated", record.model_dump(mode="json"))

        user_prompt = record.goal
        if record.target_machine:
            user_prompt = f"[Target machine: {record.target_machine}]\n{record.goal}"

        session_key = record.session_key or record.target_machine or "__auto__"
        sess = self.get_session(session_key)
        if record.continue_session and sess.messages:
            messages = list(sess.messages)
            messages[0] = {"role": "system", "content": self.effective_system_prompt}
            messages.append({"role": "user", "content": user_prompt})
        else:
            messages = [
                {"role": "system", "content": self.effective_system_prompt},
                {"role": "user", "content": user_prompt},
            ]
            if not record.continue_session:
                sess.messages = []
                sess.turns = 0
                sess.prompt_tokens = 0
                sess.completion_tokens = 0
                sess.compactions = 0

        # Rolling loop-guard state (per task)
        recent_targets: deque[str] = deque(maxlen=10)
        last_call_sig: str | None = None
        consecutive_failures = 0
        consecutive_readonly_reads = 0
        last_readonly_key: str | None = None

        try:
            threshold_tokens = int(
                self._config.llm.context_window * self._config.llm.compact_threshold_ratio
            )
            max_msgs_before_compact = max(12, int(self._config.llm.compact_max_messages))
            for step_num in range(1, record.max_steps + 1):
                # Auto-compact before local-LLM attention degrades or token window nears threshold
                if (
                    len(messages) > 10
                    and (
                        (record.prompt_tokens > 0 and record.prompt_tokens >= threshold_tokens)
                        or len(messages) >= max_msgs_before_compact
                    )
                ):
                    sess.messages = messages
                    await self.compact_session(session_key)
                    messages = list(sess.messages)
                    record.compactions = sess.compactions
                    await self._append_step(
                        record,
                        TaskStep(
                            step=step_num,
                            kind="system",
                            content=f"Auto-compacted conversation context (compaction #{sess.compactions}).",
                        ),
                    )

                pruned = prune_message_history(
                    messages,
                    max_retained_screenshots=self._config.llm.max_retained_screenshots,
                )
                reply = await self._llm.complete(pruned, self._tool_defs)

                if reply.prompt_tokens:
                    record.prompt_tokens = reply.prompt_tokens
                    sess.prompt_tokens = reply.prompt_tokens
                if reply.completion_tokens:
                    record.completion_tokens += reply.completion_tokens
                    sess.completion_tokens += reply.completion_tokens
                if reply.prompt_tokens or reply.completion_tokens:
                    await self._events.publish(
                        "session_updated", sess.to_summary(self._config.llm.context_window)
                    )

                if reply.content:
                    await self._append_step(
                        record,
                        TaskStep(step=step_num, kind="assistant", content=reply.content),
                    )

                if not reply.tool_calls:
                    messages.append({"role": "assistant", "content": reply.content or ""})
                    record.final_answer = reply.content or "(completed with no text output)"
                    record.status = TaskStatus.COMPLETED
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": reply.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in reply.tool_calls
                        ],
                    }
                )

                for tc in reply.tool_calls:
                    # Do NOT execute with {} if JSON parsing failed — return explicit parse error
                    if tc.parse_error:
                        consecutive_failures += 1
                        await self._append_step(
                            record,
                            TaskStep(
                                step=step_num,
                                kind="tool_result",
                                tool=tc.name,
                                content=tc.parse_error,
                                effect="refused",
                                verified=False,
                            ),
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": f"ARGUMENT PARSE ERROR: {tc.parse_error}",
                            }
                        )
                        continue

                    machine_id = tc.arguments.get("machine")
                    if isinstance(machine_id, str) and machine_id:
                        touched_machines.add(machine_id)

                    await self._append_step(
                        record,
                        TaskStep(
                            step=step_num,
                            kind="tool_call",
                            machine_id=str(machine_id) if machine_id else None,
                            tool=tc.name,
                            arguments=tc.arguments,
                            content=f"{tc.name}({json.dumps(tc.arguments)})",
                        ),
                    )

                    outcome = await self._executor.execute(
                        tool=tc.name,
                        arguments=tc.arguments,
                        caller=record.caller,
                        task_id=record.id,
                        session_id=record.id,
                        allow_screenshots=record.vision,
                        auto_approve=record.auto_approve,
                    )

                    await self._append_step(
                        record,
                        TaskStep(
                            step=step_num,
                            kind="tool_result",
                            machine_id=str(machine_id) if machine_id else None,
                            tool=tc.name,
                            content=outcome.text[:2000],
                            effect=outcome.effect,
                            verified=outcome.verified,
                            has_screenshot=bool(outcome.screenshot_b64),
                        ),
                    )

                    tool_payload = outcome.text
                    # Cap huge raw accessibility/DOM dumps ONCE at append time so they never
                    # bloat prompt tokens or trigger repeated KV-cache invalidation later.
                    max_live_tool_chars = 12_000
                    if len(tool_payload) > max_live_tool_chars:
                        tool_payload = (
                            tool_payload[:max_live_tool_chars]
                            + f"\n... [capped at {max_live_tool_chars} of {len(outcome.text)} chars; "
                            "narrow with `query` or lower `max_elements`]"
                        )
                    if outcome.escalation:
                        tool_payload += f"\n[escalation hint: {json.dumps(outcome.escalation)}]"

                    # Repetition / Loop Guard — appended directly to role="tool" (never mid-chat system!)
                    guard_notes: list[str] = []
                    call_sig = f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True)}"
                    if tc.name not in ("wait", "list_windows") and call_sig == last_call_sig:
                        guard_notes.append(
                            "You just issued the exact same tool call twice with identical arguments. "
                            "Do NOT repeat it again — use the result you already have, switch approach, or call ask_user."
                        )
                    last_call_sig = call_sig

                    target_key = _loop_target_key(tc.name, tc.arguments)
                    if tc.name in ("browser_state", "get_window_state") and target_key:
                        if target_key == last_readonly_key:
                            consecutive_readonly_reads += 1
                        else:
                            last_readonly_key = target_key
                            consecutive_readonly_reads = 1
                    elif tc.name not in ("wait", "list_windows"):
                        consecutive_readonly_reads = 0
                        last_readonly_key = None

                    if consecutive_readonly_reads >= 5:
                        guard_notes.append(
                            f"HARD LOOP BREAKER: You have called '{tc.name}' on the same target "
                            f"{consecutive_readonly_reads} consecutive times without taking an action. "
                            "STOP calling it again. Either call `ask_user` right now to ask the operator "
                            "how to resolve the blocker, or return your final answer explaining what you found."
                        )
                    elif consecutive_readonly_reads >= 3:
                        guard_notes.append(
                            f"You have read '{target_key}' {consecutive_readonly_reads} times in a row "
                            "without acting. Stop re-querying — act on what you have, or call `ask_user` if blocked."
                        )

                    if target_key:
                        recent_targets.append(target_key)
                        target_hits = sum(1 for item in recent_targets if item == target_key)
                        if target_hits >= 4 and consecutive_readonly_reads < 3:
                            guard_notes.append(
                                f"You have acted on '{target_key}' {target_hits} times in the last 10 steps. "
                                "Stop iterating on the same target — use what you already extracted, switch tools "
                                "(e.g. `browser_prepare` for web pages), or call `ask_user`."
                            )

                    if outcome.ok:
                        consecutive_failures = 0
                    else:
                        consecutive_failures += 1
                        if consecutive_failures >= 3:
                            guard_notes.append(
                                f"{consecutive_failures} consecutive tool calls failed. "
                                "Stop retrying the same strategy — diagnose the error, switch tools, or call `ask_user`."
                            )

                    if guard_notes:
                        tool_payload = f"{tool_payload}\n\n[LOOP GUARD: {' '.join(guard_notes)}]".strip()

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": tool_payload or ("ok" if outcome.ok else "error"),
                        }
                    )

                    if record.vision and outcome.screenshot_b64:
                        messages.append(
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": f"Screenshot from {tc.name} on {machine_id or 'machine'}:",
                                    },
                                    {
                                        "type": "image_url",
                                        "image_url": {
                                            "url": f"data:{outcome.screenshot_mime};base64,{outcome.screenshot_b64}"
                                        },
                                    },
                                ],
                            }
                        )
            else:
                record.status = TaskStatus.FAILED
                record.error = f"Reached max_steps limit ({record.max_steps}) without completing"

        except asyncio.CancelledError:
            record.status = TaskStatus.CANCELLED
            record.error = "Cancelled by operator"
        except Exception as exc:
            record.status = TaskStatus.FAILED
            record.error = str(exc)
        finally:
            record.finished_at = utc_now()
            # Persist pruned conversation memory for multi-turn follow-ups on this machine
            if record.status == TaskStatus.COMPLETED:
                sess.messages = prune_message_history(
                    messages,
                    max_retained_screenshots=1,
                )
                sess.turns += 1
                await self._events.publish(
                    "session_updated", sess.to_summary(self._config.llm.context_window)
                )
            self._executor.clear_session(record.id)
            for mid in touched_machines:
                try:
                    await self._registry.get_adapter(mid).end_session(record.id)
                except Exception:
                    pass
            self._audit.record(
                AuditEntry(
                    event=f"task_{record.status.value}",
                    caller=record.caller,
                    task_id=record.id,
                    machine_id=record.target_machine,
                    ok=record.status == TaskStatus.COMPLETED,
                    summary=(record.final_answer or record.error or "")[:300],
                )
            )
            await self._events.publish("task_updated", record.model_dump(mode="json"))
            self._runners.pop(record.id, None)

        return record
