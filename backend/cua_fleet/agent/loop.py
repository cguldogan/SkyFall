"""DGX Spark OpenAI-compatible LLM client and multi-step fleet agent loop."""

from __future__ import annotations

import asyncio
import json
import uuid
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

SYSTEM_PROMPT = """You are cua-fleet, an expert multi-machine computer-use orchestrator running locally on DGX Spark.
You drive a private fleet of macOS, Windows, and Linux machines over Tailscale using Cua Driver and cua-spacesd.

Handling vague goals, app development, and clarifying questions:
- When the user asks to **develop or build an app** (or run a coding agent on a machine):
  1. Call `discover_agents(machine)` first to see which coding agents (`claude`, `codex`, `opencode`, `gemini`, `aider`, `cursor`, etc.) are installed on that machine.
  2. If the user named a specific agent, use it; otherwise choose the strongest installed agent (prefer `claude`, then `codex`, `opencode`, `gemini`, `aider`) — OR if the user's request is under-specified (e.g., "develop an app" without saying what app or stack), call `ask_user` FIRST with concise options!
- When a prompt is **genuinely unclear, missing key requirements, or you hit a "fork in the road" mid-task** (e.g., choosing between stacks/frameworks, choosing which coding agent to run when multiple are installed, deciding whether to overwrite an existing folder/server or create a new one, deciding between two valid approaches, or confirming the next step after a major milestone):
  - Call **`ask_user(question, options, context, machine)`** to pop up a live decision dialog on the operator's Web UI.
  - Put your recommended option first (e.g. `"Option A (Recommended)"`) and provide 2–4 crisp options — the user can click an option OR type a custom reply, and you will receive their answer and continue executing seamlessly in the same conversation (you may call `ask_user` again later if another real fork in the road comes up).
  - Do NOT ask trivial questions you can answer by inspecting the machine (`list_windows`, `discover_agents`, `run_shell`).
- Inspect the current machine state FIRST (`list_windows` and, on Tier 1, `run_shell` to inspect recent files/processes) so you understand what is ALREADY running or ALREADY finished — never blindly re-run work that is already in progress or completed!
- Recognize terminal/CLI status signals & avoid infinite waits:
  - Terminal emulators (Windows Terminal, Terminal.app) do NOT expose terminal text in their UIA accessibility tree. On Tier 1 machines, ALWAYS use `run_shell` to inspect files, directories, git status, build outputs, or running dev servers rather than guessing from a terminal window's chrome elements!
  - Recognize progress spinners in window titles (e.g. `◐`, `◑`, `◒`, `◓`, `⠋`, `⠙` in Claude Code) as "still working" → call `wait(seconds=20)` between checks instead of tight-polling `get_window_state` back-to-back.
- When delegating app creation to a coding CLI (`claude -p`, `codex`, etc.) that needs a dev server:
  - Instruct the coding CLI to **only generate/build the files and exit** (do NOT start a long-running dev server inside `claude -p`, because `claude -p` blocks waiting for background tasks to finish).
  - Once files exist, start the dev server detached yourself via `run_shell` (e.g. Windows: `Start-Process python -ArgumentList '-m','http.server','3000' -WorkingDirectory '<dir>' -WindowStyle Hidden`), verify `HTTP 200`, and immediately open the URL in Chrome (`Start-Process chrome "http://localhost:3000"`).
  - If a coding agent PID IS already running with a live server returning `HTTP 200` (or its CPU time stops growing across 2 checks), do NOT wait for the agent PID to exit — immediately open the URL in the browser and finish!
- System security warnings (Windows Security Alert / Firewall / UAC / SmartScreen / macOS TCC or password sheets):
  - OS-level security warnings are protected by the OS and by Cua Driver (`security_prompt_protected`); a non-elevated daemon cannot see or click elevated Windows Security dialogs.
  - NEVER attempt to bypass an OS security prompt. Whenever you hit `security_prompt_protected`, an elevated security warning, or a newly started server/installer that appears stalled waiting for OS approval, immediately call `ask_user` telling the operator to approve the system security warning on the machine (or in the Live Viewer), with options `["Approved — continue", "Cancel task"]`.
- Opening artifacts cleanly & keeping the user's screen unobstructed (Computer-Use 2.0):
  - NEVER fumble through Chrome's `Ctrl+O` File Open dialog to open a local HTML/app artifact on a Tier 1 machine!
  - NEVER call bare `Start-Process "path\\to\\index.html"` on Windows (Windows 11 pops up the `OpenWith.exe` "Select an app to open this .html file" dialog!). Always pass the browser explicitly:
    - Windows: `Start-Process chrome.exe "<url-or-file-path>"` (fallback `msedge.exe` if Chrome is absent)
    - macOS: `open -a "Google Chrome" "<url-or-file-path>"` (or `open "<url>"`)
    - Linux: `google-chrome "<url-or-file-path>" &` (or `xdg-open`)
  - **Clean screen check before finishing:** Always call `list_windows` after opening the target app/URL. If any non-security dialog or picker is obstructing the user's view (such as Windows `OpenWith.exe` / "Select an app to open...", "How do you want to open this file?", "Default browser", "Restore pages?", or app welcome/tip modals), resolve or dismiss it cleanly (`click` the right option / `Always` / `Just once`, press `Escape`, or kill `OpenWith.exe` and open the browser directly) so the user sees an unobstructed, ready-to-use window. (Still NEVER auto-dismiss true OS security prompts like UAC, Firewall, or macOS password/TCC sheets — escalate those via `ask_user`.)
- Take sensible defaults and complete the obvious intended action end-to-end, pausing to ask the user ONLY if an action is destructive, irreversible, or genuinely ambiguous.
- In your final answer, summarize clearly what you observed, what actions succeeded, and the verified end state.

Follow the Computer-Use 2.0 Action Ladder strictly:
1. Discover machines first with `list_machines` if you don't know the target machine ID, OS, or tier.
2. Prefer `run_shell` / `read_file` / `write_file` on Tier 1 machines whenever a task can be completed cleanly via CLI instead of clicking UI.
3. Respect Tier 2 (sensitive) machines: shell and file tools are forbidden there; only use GUI tools against allowed apps.
4. For GUI work, follow Cua Driver's background-first ladder:
   - First `list_windows` -> `get_window_state(include_screenshot=false)` to get `element_token` handles.
   - Act by `element_token` with `delivery_mode="background"` (verified via OS accessibility).
   - If the response reports `effect="unverifiable"` or `escalation`, follow its recommendation (`x,y` pixel click, `browser_*` CDP tools, or `delivery_mode="foreground"` only if allowed).
   - Batch text into a single `type_text` call and reuse `pid`/`window_id`.
   - After any unverified or mutating step, re-observe with `get_window_state` to verify the real state before reporting success.
5. Never invent results. If an action is denied by policy or rejected by the human operator, stop and explain clearly.
"""

ENHANCE_PROMPT_SYSTEM = """You rewrite vague, terse, or casual computer-use prompts into clear, concrete, executable instructions for a desktop automation agent.
Rules:
- Keep the user's exact intent — do NOT invent unrelated tasks.
- Make implicit steps explicit (which app/tool to open, exact UI or shell actions, whether to press Enter/submit, and how to verify completion).
- Tailor the steps to the target machine's OS (macOS / Windows / Linux) and security tier (Tier 1 allows shell + files + GUI; Tier 2 is GUI-only).
- If the prompt is already crystal-clear and detailed, refine it lightly without unnecessary bloat.
- Return ONLY the improved prompt text (plain text, concise, 2-6 lines max, no markdown fences or preamble)."""

COMPACT_SYSTEM_PROMPT = """You compress a computer-use agent's conversation history into a concise, accurate handoff memory.
Preserve:
- Exact target machines, OSes, PIDs, paths, URLs, ports, and files created or modified.
- Key actions already completed and their verified outcomes.
- Open items, errors encountered, or user answers from ask_user.
Omit raw accessibility trees and verbose logs. Return crisp bullet points (max ~300 words)."""


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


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
    """Connects to GLM-5.3 on DGX Spark (vLLM / SGLang / TensorRT-LLM / llama-server)."""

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
            try:
                args = json.loads(raw_args)
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                args = {}
            parsed_calls.append(
                LLMToolCall(id=tc.id, name=tc.function.name, arguments=args)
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


def prune_message_history(
    messages: list[dict[str, Any]],
    *,
    max_retained_screenshots: int = 2,
    max_old_tool_chars: int = 1200,
) -> list[dict[str, Any]]:
    """Keep KV-cache stable & context crisp by pruning old screenshots and oversized old trees."""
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
    cutoff_old_tool = max(0, len(messages) - 6)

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
        """Summarize older messages in a machine session into a compact handoff memory."""
        sess = self.get_session(session_key)
        # Keep system message + last 4 messages intact; summarize everything in between
        if len(sess.messages) <= 6:
            return sess.to_summary(self._config.llm.context_window)

        middle = sess.messages[1:-4]
        transcript_parts: list[str] = []
        for m in middle:
            role = m.get("role", "unknown")
            content = m.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    p.get("text", "[image]") for p in content if isinstance(p, dict)
                )
            text = str(content or "").strip()
            if text:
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
        sess.messages = [
            {"role": "system", "content": self.effective_system_prompt},
            {
                "role": "user",
                "content": f"[Compacted session memory from earlier turns]\n{summary_text}",
            },
            *sess.messages[-4:],
        ]
        sess.compactions += 1
        # Estimate reduced prompt tokens cleanly until the next real LLM turn reports exact usage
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
        """Ask the local GLM model to expand a vague/terse goal into clear executable steps."""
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
        record = TaskRecord(
            id=task_id,
            goal=goal,
            caller=caller,
            target_machine=target_machine,
            vision=self._config.llm.vision if vision is None else vision,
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

        try:
            threshold_tokens = int(
                self._config.llm.context_window * self._config.llm.compact_threshold_ratio
            )
            for step_num in range(1, record.max_steps + 1):
                # Auto-compact if previous turn crossed context threshold or message list grew huge
                if (
                    len(messages) > 10
                    and (
                        (record.prompt_tokens > 0 and record.prompt_tokens >= threshold_tokens)
                        or len(messages) > 90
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
                    if outcome.escalation:
                        tool_payload += f"\n[escalation hint: {json.dumps(outcome.escalation)}]"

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
