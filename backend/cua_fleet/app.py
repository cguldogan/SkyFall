"""FastAPI Control Plane application: REST API, WebSocket live stream, Fleet MCP, Live Viewer Proxy, Web UI."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from cua_fleet.agent import FleetToolExecutor, LLMClient, TaskOrchestrator
from cua_fleet.agent.loop import SYSTEM_PROMPT as DEFAULT_SYSTEM_PROMPT
from cua_fleet.audit import AuditLog
from cua_fleet.config import (
    CURRENT_SCHEMA_VERSION,
    FleetConfig,
    MachineConfig,
    MachinePolicy,
    dump_config_yaml,
    migrate_raw_config,
    save_config_atomic,
)
from cua_fleet.events import EventBus
from cua_fleet.mcp_server import build_mcp_router, resolve_caller
from cua_fleet.paths import default_static_dir
from cua_fleet.policy import ApprovalBroker, PolicyEngine, QuestionBroker
from cua_fleet.proxy import build_proxy_router
from cua_fleet.registry import FleetRegistry
from cua_fleet.stt import LocalWhisperSTT


class CreateTaskBody(BaseModel):
    goal: str = Field(..., min_length=1)
    target_machine: str | None = None
    vision: bool | None = None
    auto_approve: bool = False
    continue_session: bool = True
    max_steps: int | None = None
    wait: bool = False


class EnhancePromptBody(BaseModel):
    goal: str = Field(..., min_length=1)
    target_machine: str | None = None


class UpdateLLMSettingsBody(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    api_key_inline: str | None = None
    clear_api_key: bool = False
    context_window: int | None = None
    vision: bool | None = None
    temperature: float | None = None
    max_steps: int | None = None
    max_tokens: int | None = None
    compact_threshold_ratio: float | None = None
    system_prompt: str | None = None
    reset_system_prompt: bool = False


class TestLLMConnectionBody(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    api_key_inline: str | None = None


class MachineUpsertBody(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    os: Literal["macos", "windows", "linux"]
    tier: Literal[1, 2, 3] = 1
    transport: Literal["spacesd", "ssh_driver", "local_driver"] = "spacesd"
    host: str | None = None
    port: int = 3211
    scheme: Literal["http", "https"] = "http"
    ssh_target: str | None = None
    cua_driver_path: str = "cua-driver"
    token_env: str | None = None
    tags: list[str] = Field(default_factory=list)
    description: str = ""
    probe: bool = True


class ConfigImportBody(BaseModel):
    yaml_text: str = Field(..., min_length=1)


class UpdateMachinePolicyBody(BaseModel):
    allow_shell: bool | None = None
    allow_files: bool | None = None
    allow_foreground: bool | None = None
    require_approval_for_shell: bool | None = None
    require_approval_for_foreground: bool | None = None
    require_approval_for_actions: bool | None = None


class ResolveApprovalBody(BaseModel):
    decision: Literal["approve", "approve_session", "deny"]
    resolved_by: str = "webui-operator"


class RespondQuestionBody(BaseModel):
    answer: str | None = None
    cancel: bool = False


class QuickInspectBody(BaseModel):
    pid: int
    window_id: str


_WINDOW_LINE_RE = re.compile(
    r'^-\s+(?P<app>.+?)\s+\(pid\s+(?P<pid>\d+)\)\s+'
    r'(?:"(?P<title>[^"]*)"|\(no title\))\s+'
    r'\[window_id:\s*(?P<window_id>[^\]]+)\]'
    r'(?P<flags>.*)$'
)


def parse_windows_list(text: str) -> list[dict[str, Any]]:
    """Parse cua-driver list_windows output (either JSON or bullet-list text)."""
    stripped = (text or "").strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(stripped)
            raw_list = obj.get("windows") or obj.get("items") or [] if isinstance(obj, dict) else obj
            out: list[dict[str, Any]] = []
            for w in raw_list:
                if isinstance(w, dict) and w.get("pid") is not None and (w.get("window_id") or w.get("id")):
                    out.append(
                        {
                            "pid": int(w["pid"]),
                            "window_id": str(w.get("window_id") or w.get("id")),
                            "app": str(w.get("app") or w.get("app_name") or w.get("bundle_id") or ""),
                            "title": str(w.get("title") or w.get("name") or ""),
                            "off_screen": bool(w.get("off_screen", False)),
                        }
                    )
            return out
        except json.JSONDecodeError:
            pass

    windows: list[dict[str, Any]] = []
    for line in stripped.splitlines():
        m = _WINDOW_LINE_RE.match(line.strip())
        if not m:
            continue
        flags = m.group("flags") or ""
        windows.append(
            {
                "pid": int(m.group("pid")),
                "window_id": m.group("window_id").strip(),
                "app": m.group("app").strip(),
                "title": (m.group("title") or "").strip(),
                "off_screen": "off-screen" in flags.lower(),
            }
        )
    windows.sort(key=lambda w: (w["off_screen"], not bool(w["title"]), w["app"].lower()))
    return windows


def create_app(
    config: FleetConfig,
    *,
    config_path: Path | None = None,
    llm_client: LLMClient | None = None,
    static_dir: Path | None = None,
    probe_on_startup: bool = True,
) -> FastAPI:
    events = EventBus()
    audit = AuditLog(config.server.expanded_audit_path)
    registry = FleetRegistry(config, events)
    policy = PolicyEngine(config)
    approvals = ApprovalBroker(events, timeout_secs=config.server.approval_timeout_secs)
    questions = QuestionBroker(events, timeout_secs=config.server.approval_timeout_secs)
    executor = FleetToolExecutor(config, registry, policy, approvals, audit, questions=questions)
    orchestrator = TaskOrchestrator(
        config=config,
        registry=registry,
        executor=executor,
        events=events,
        audit=audit,
        llm_client=llm_client,
    )

    proxy_router = build_proxy_router(registry.get_config)
    stt = LocalWhisperSTT(model_path=config.server.whisper_model_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        probe_task: asyncio.Task[Any] | None = None
        if probe_on_startup:
            probe_task = asyncio.create_task(registry.probe_all())
        try:
            yield
        finally:
            if probe_task and not probe_task.done():
                probe_task.cancel()
            await orchestrator.cancel_all()
            await approvals.cancel_all()
            await questions.cancel_all()
            await registry.close_all()
            await stt.close()
            proxy_client = getattr(proxy_router, "http_client", None)
            if proxy_client is not None:
                await proxy_client.aclose()
            audit.close()

    app = FastAPI(title="SkyFall", version="0.1.0", lifespan=lifespan)
    app.state.config = config
    app.state.registry = registry
    app.state.policy = policy
    app.state.approvals = approvals
    app.state.questions = questions
    app.state.executor = executor
    app.state.orchestrator = orchestrator
    app.state.events = events
    app.state.audit = audit
    app.state.stt = stt

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            f"http://127.0.0.1:{config.server.port}",
            f"http://localhost:{config.server.port}",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount Secure-Context Live Viewer reverse proxy (/proxy/{machine_id}/...)
    app.include_router(proxy_router)

    # Mount Streamable-HTTP Fleet MCP server (/mcp)
    app.include_router(
        build_mcp_router(config=config, orchestrator=orchestrator, executor=executor)
    )

    # ------------------------------------------------------------------
    # REST API (/api/v1/...)
    # ------------------------------------------------------------------
    @app.get("/api/v1/health")
    async def api_health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": app.version,
            "schema_version": config.schema_version,
            "llm": {
                "base_url": config.llm.base_url,
                "model": config.llm.model,
                "context_window": config.llm.context_window,
                "vision": config.llm.vision,
            },
            "stt": stt.status(),
            "public_url": config.server.effective_public_url,
            "machines_count": len(config.machines),
            "pending_approvals": len(approvals.list_requests(pending_only=True)),
        }

    @app.post("/api/v1/stt/transcribe")
    async def api_stt_transcribe(request: Request, lang: str = "auto") -> dict[str, Any]:
        """Transcribe browser MediaRecorder audio locally via whisper.cpp (no cloud, no LLM)."""
        if not stt.available:
            raise HTTPException(
                status_code=503,
                detail="Local Whisper STT is unavailable (install whisper-cpp + ffmpeg and set whisper_model_path).",
            )
        audio_bytes = await request.body()
        content_type = request.headers.get("content-type", "audio/webm")
        try:
            return await stt.transcribe(audio_bytes, content_type=content_type, language=lang)
        except ValueError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Local STT error: {exc}") from exc

    def _serialize_machine(m: MachineConfig) -> dict[str, Any]:
        h = registry.get_health(m.id)
        frame = registry.get_latest_frame(m.id)
        return {
            "id": m.id,
            "name": m.name,
            "os": m.os,
            "tier": m.tier,
            "transport": m.transport,
            "host": m.host or m.ssh_target or "localhost",
            "port": m.port,
            "scheme": m.scheme,
            "ssh_target": m.ssh_target,
            "cua_driver_path": m.cua_driver_path,
            "token_env": m.token_env,
            "tags": m.tags,
            "description": m.description,
            "allowed_callers": m.allowed_callers,
            "policy": m.policy.model_dump(mode="json"),
            "health": h.model_dump(mode="json") if h else None,
            "active_owner": registry.active_owner(m.id),
            "latest_frame": frame.model_dump(mode="json") if frame else None,
        }

    def _build_machine_config(
        body: MachineUpsertBody, existing: MachineConfig | None = None
    ) -> MachineConfig:
        clean_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", body.id.strip()).strip("-").lower()
        if not clean_id:
            raise HTTPException(status_code=422, detail="Machine ID must contain letters or digits.")
        if existing is not None:
            policy = existing.policy.model_copy(deep=True)
        elif body.tier == 2:
            policy = MachinePolicy(
                allow_shell=False,
                allow_files=False,
                allow_foreground=False,
                require_approval_for_actions=True,
            )
        else:
            policy = MachinePolicy(
                allow_shell=True,
                allow_files=True,
                allow_foreground=True,
                require_approval_for_shell=True,
                require_approval_for_foreground=False,
            )
        try:
            return MachineConfig(
                id=clean_id,
                name=body.name.strip(),
                os=body.os,
                tier=body.tier,
                transport=body.transport,
                host=(body.host or "").strip() or None,
                port=body.port,
                scheme=body.scheme,
                ssh_target=(body.ssh_target or "").strip() or None,
                cua_driver_path=(body.cua_driver_path or "cua-driver").strip() or "cua-driver",
                token_env=(body.token_env or "").strip() or None,
                tags=[t.strip() for t in body.tags if t.strip()],
                description=body.description.strip(),
                allowed_callers=list(existing.allowed_callers) if existing else [],
                policy=policy,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/v1/machines")
    async def api_list_machines() -> list[dict[str, Any]]:
        return [_serialize_machine(m) for m in registry.list_configs()]

    @app.post("/api/v1/machines", status_code=201)
    async def api_create_machine(body: MachineUpsertBody) -> dict[str, Any]:
        machine = _build_machine_config(body)
        if registry.get_config(machine.id) is not None:
            raise HTTPException(
                status_code=409, detail=f"Machine '{machine.id}' already exists."
            )
        try:
            await registry.upsert_machine(machine)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        persisted = _persist_config()
        if body.probe:
            try:
                await asyncio.wait_for(registry.probe_one(machine.id), timeout=4.0)
            except Exception:
                pass
        data = _serialize_machine(machine)
        data["persisted"] = persisted
        return data

    @app.put("/api/v1/machines/{machine_id}")
    async def api_update_machine(machine_id: str, body: MachineUpsertBody) -> dict[str, Any]:
        existing = registry.get_config(machine_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        updated_body = body.model_copy(update={"id": machine_id})
        machine = _build_machine_config(updated_body, existing=existing)
        try:
            await registry.upsert_machine(machine)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        persisted = _persist_config()
        if body.probe:
            try:
                await asyncio.wait_for(registry.probe_one(machine.id), timeout=4.0)
            except Exception:
                pass
        data = _serialize_machine(machine)
        data["persisted"] = persisted
        return data

    @app.delete("/api/v1/machines/{machine_id}")
    async def api_delete_machine(machine_id: str) -> dict[str, Any]:
        try:
            removed = await registry.remove_machine(machine_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        persisted = _persist_config()
        return {"ok": True, "deleted": machine_id, "persisted": persisted}

    @app.post("/api/v1/machines/probe")
    async def api_probe_all() -> list[dict[str, Any]]:
        results = await registry.probe_all()
        return [r.model_dump(mode="json") for r in results]

    @app.post("/api/v1/machines/{machine_id}/probe")
    async def api_probe_one(machine_id: str) -> dict[str, Any]:
        if registry.get_config(machine_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        res = await registry.probe_one(machine_id)
        return res.model_dump(mode="json")

    @app.get("/api/v1/machines/{machine_id}/windows")
    async def api_machine_windows(machine_id: str) -> dict[str, Any]:
        if registry.get_config(machine_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        outcome = await executor.execute(
            tool="list_windows",
            arguments={"machine": machine_id},
            caller="webui",
            allow_screenshots=False,
        )
        data = outcome.model_dump(mode="json")
        data["windows"] = parse_windows_list(outcome.text)
        return data

    @app.post("/api/v1/machines/{machine_id}/capture-window")
    async def api_capture_window(machine_id: str, body: QuickInspectBody) -> dict[str, Any]:
        """Manually refresh the scoped live frame for a Tier 2 (or Tier 1) window."""
        if registry.get_config(machine_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        outcome = await executor.execute(
            tool="get_window_state",
            arguments={
                "machine": machine_id,
                "pid": body.pid,
                "window_id": body.window_id,
                "include_screenshot": True,
                "max_elements": 40,
                "max_depth": 4,
            },
            caller="webui",
            allow_screenshots=True,
        )
        return outcome.model_dump(mode="json")

    @app.post("/api/v1/prompt/enhance")
    async def api_enhance_prompt(body: EnhancePromptBody) -> dict[str, Any]:
        try:
            enhanced = await orchestrator.enhance_prompt(
                goal=body.goal,
                target_machine=body.target_machine,
            )
            return {"ok": True, "original": body.goal, "enhanced": enhanced}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/v1/tasks")
    async def api_list_tasks(limit: int = 50) -> list[dict[str, Any]]:
        return [t.model_dump(mode="json") for t in orchestrator.list_tasks(limit=limit)]

    @app.delete("/api/v1/tasks")
    async def api_clear_tasks() -> dict[str, Any]:
        cleared = orchestrator.clear_finished_tasks()
        await events.publish("tasks_cleared", {"cleared": cleared})
        return {"ok": True, "cleared": cleared}

    @app.post("/api/v1/tasks")
    async def api_create_task(body: CreateTaskBody, request: Request) -> dict[str, Any]:
        resolved = resolve_caller(request, config)
        if resolved is None:
            raise HTTPException(status_code=401, detail="Unauthorized caller")
        caller_id, _ = resolved
        # Requests from the local Web UI carry no bearer token and default to webui
        if caller_id == "local-agent" and not request.headers.get("x-cua-caller"):
            caller_id = "webui"
        rec = await orchestrator.start_task(
            goal=body.goal,
            caller=caller_id,
            target_machine=body.target_machine,
            vision=body.vision,
            # Only allow auto_approve when explicitly toggled by the Web UI operator
            auto_approve=bool(body.auto_approve and caller_id == "webui"),
            continue_session=body.continue_session,
            max_steps=body.max_steps,
        )
        if body.wait:
            rec = await orchestrator.wait_for_task(rec.id)
        return rec.model_dump(mode="json")

    @app.get("/api/v1/tasks/{task_id}")
    async def api_get_task(task_id: str) -> dict[str, Any]:
        rec = orchestrator.get_task(task_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return rec.model_dump(mode="json")

    @app.post("/api/v1/tasks/{task_id}/cancel")
    async def api_cancel_task(task_id: str) -> dict[str, Any]:
        rec = await orchestrator.cancel_task(task_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return rec.model_dump(mode="json")

    @app.post("/api/v1/emergency-stop")
    async def api_emergency_stop() -> dict[str, Any]:
        cancelled_tasks = await orchestrator.cancel_all()
        cancelled_approvals = await approvals.cancel_all()
        cancelled_questions = await questions.cancel_all()
        await events.publish(
            "emergency_stop",
            {
                "cancelled_tasks": cancelled_tasks,
                "cancelled_approvals": cancelled_approvals,
                "cancelled_questions": cancelled_questions,
            },
        )
        return {
            "ok": True,
            "cancelled_tasks": cancelled_tasks,
            "cancelled_approvals": cancelled_approvals,
            "cancelled_questions": cancelled_questions,
        }

    @app.get("/api/v1/questions")
    async def api_list_questions(pending_only: bool = False) -> list[dict[str, Any]]:
        return [
            q.model_dump(mode="json")
            for q in questions.list_questions(pending_only=pending_only)
        ]

    @app.post("/api/v1/questions/{question_id}")
    async def api_respond_question(
        question_id: str, body: RespondQuestionBody
    ) -> dict[str, Any]:
        try:
            item = await questions.respond(
                question_id, answer=body.answer, cancel=body.cancel
            )
            return item.model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/approvals")
    async def api_list_approvals(pending_only: bool = False) -> list[dict[str, Any]]:
        return [
            r.model_dump(mode="json")
            for r in approvals.list_requests(pending_only=pending_only)
        ]

    @app.post("/api/v1/approvals/{approval_id}")
    async def api_resolve_approval(
        approval_id: str, body: ResolveApprovalBody
    ) -> dict[str, Any]:
        try:
            req = await approvals.resolve(
                approval_id, body.decision, resolved_by=body.resolved_by
            )
            return req.model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/audit")
    async def api_audit(
        limit: int = 100, machine_id: str | None = None, caller: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            e.model_dump(mode="json")
            for e in audit.list_recent(limit=limit, machine_id=machine_id, caller=caller)
        ]

    @app.delete("/api/v1/audit")
    async def api_clear_audit() -> dict[str, Any]:
        cleared = audit.clear()
        await events.publish("audit_cleared", {"cleared": cleared})
        return {"ok": True, "cleared": cleared}

    def _persist_config() -> bool:
        if config_path is None:
            return False
        save_config_atomic(config, config_path, create_backup=True)
        return True

    @app.get("/api/v1/sessions")
    async def api_list_sessions() -> list[dict[str, Any]]:
        return orchestrator.list_sessions()

    @app.post("/api/v1/sessions/{session_key}/compact")
    async def api_compact_session(session_key: str) -> dict[str, Any]:
        try:
            return await orchestrator.compact_session(session_key)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.delete("/api/v1/sessions/{session_key}")
    async def api_reset_session(session_key: str) -> dict[str, Any]:
        return await orchestrator.reset_session(session_key)

    @app.get("/api/v1/settings")
    async def api_get_settings() -> dict[str, Any]:
        return {
            "version": app.version,
            "schema_version": config.schema_version,
            "config_path": str(config_path) if config_path else None,
            "llm": {
                "base_url": config.llm.base_url,
                "model": config.llm.model,
                "api_key_env": config.llm.api_key_env,
                "api_key_source": config.llm.api_key_source,
                "has_api_key": config.llm.api_key_source != "fallback",
                "context_window": config.llm.context_window,
                "vision": config.llm.vision,
                "temperature": config.llm.temperature,
                "max_steps": config.llm.max_steps,
                "max_tokens": config.llm.max_tokens,
                "compact_threshold_ratio": config.llm.compact_threshold_ratio,
                "system_prompt": orchestrator.effective_system_prompt,
                "is_custom_system_prompt": bool((config.llm.system_prompt or "").strip()),
                "default_system_prompt": DEFAULT_SYSTEM_PROMPT,
            },
            "server": {
                "host": config.server.host,
                "port": config.server.port,
                "public_url": config.server.effective_public_url,
                "approval_timeout_secs": config.server.approval_timeout_secs,
            },
        }

    @app.put("/api/v1/settings/llm")
    async def api_update_llm(body: UpdateLLMSettingsBody) -> dict[str, Any]:
        if body.reset_system_prompt:
            config.llm.system_prompt = None
        if body.clear_api_key:
            config.llm.api_key_inline = None
        updates = body.model_dump(
            exclude_none=True, exclude={"reset_system_prompt", "clear_api_key"}
        )
        for field_name, val in updates.items():
            if field_name == "system_prompt":
                cleaned = str(val).strip()
                config.llm.system_prompt = (
                    None
                    if (not cleaned or cleaned == DEFAULT_SYSTEM_PROMPT.strip())
                    else cleaned
                )
            elif field_name == "api_key_inline":
                cleaned_key = str(val).strip()
                if cleaned_key:
                    config.llm.api_key_inline = cleaned_key
            elif field_name == "api_key_env":
                cleaned_env = str(val).strip()
                if cleaned_env:
                    config.llm.api_key_env = cleaned_env
            else:
                setattr(config.llm, field_name, val)
        orchestrator.reload_llm_client()
        persisted = _persist_config()
        payload = {
            "ok": True,
            "persisted": persisted,
            "llm": {
                "base_url": config.llm.base_url,
                "model": config.llm.model,
                "api_key_env": config.llm.api_key_env,
                "api_key_source": config.llm.api_key_source,
                "has_api_key": config.llm.api_key_source != "fallback",
                "context_window": config.llm.context_window,
                "vision": config.llm.vision,
                "temperature": config.llm.temperature,
                "max_steps": config.llm.max_steps,
                "max_tokens": config.llm.max_tokens,
                "compact_threshold_ratio": config.llm.compact_threshold_ratio,
                "system_prompt": orchestrator.effective_system_prompt,
                "is_custom_system_prompt": bool((config.llm.system_prompt or "").strip()),
            },
        }
        await events.publish("settings_updated", payload)
        return payload

    @app.post("/api/v1/settings/llm/test")
    async def api_test_llm(body: TestLLMConnectionBody) -> dict[str, Any]:
        """Probe an OpenAI-compatible /models endpoint without spending tokens."""
        base_url = (body.base_url or config.llm.base_url).strip().rstrip("/")
        target_model = (body.model or config.llm.model).strip()
        env_var = (body.api_key_env or config.llm.api_key_env).strip()
        resolved_key = (
            (body.api_key_inline or "").strip()
            or config.llm.api_key_inline
            or os.environ.get(env_var)
            or config.llm.api_key_fallback
        )
        headers: dict[str, str] = {"Accept": "application/json"}
        if resolved_key:
            headers["Authorization"] = f"Bearer {resolved_key}"

        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(f"{base_url}/models", headers=headers)
            latency_ms = round((time.monotonic() - t0) * 1000)
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "models": [],
                    "model_found": False,
                    "error": f"HTTP {resp.status_code}: {resp.text[:240]}",
                }
            models: list[str] = []
            try:
                payload = resp.json()
                raw_items = payload.get("data") if isinstance(payload, dict) else payload
                if isinstance(raw_items, list):
                    for item in raw_items:
                        if isinstance(item, dict) and item.get("id"):
                            models.append(str(item["id"]))
                        elif isinstance(item, str):
                            models.append(item)
            except Exception:
                pass
            models = sorted(dict.fromkeys(models))[:100]
            return {
                "ok": True,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "models": models,
                "model_found": bool(target_model and target_model in models),
                "error": None,
            }
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "status_code": None,
                "latency_ms": latency_ms,
                "models": [],
                "model_found": False,
                "error": str(exc),
            }

    @app.get("/api/v1/settings/config/export")
    async def api_export_config() -> dict[str, Any]:
        """Export current fleet.yaml with inline secrets stripped for safe sharing/backup."""
        return {
            "filename": "fleet.yaml",
            "schema_version": CURRENT_SCHEMA_VERSION,
            "yaml_text": dump_config_yaml(config, include_secrets=False),
        }

    @app.post("/api/v1/settings/config/import")
    async def api_import_config(body: ConfigImportBody) -> dict[str, Any]:
        """Validate, migrate, and apply an imported fleet.yaml safely (with automatic .bak backup)."""
        try:
            raw = yaml.safe_load(body.yaml_text)
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid YAML: {exc}") from exc
        if not isinstance(raw, dict):
            raise HTTPException(status_code=422, detail="Config root must be a YAML mapping.")
        migrated, _ = migrate_raw_config(raw)
        try:
            parsed = FleetConfig.model_validate(migrated)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid config schema: {exc}") from exc

        # Preserve existing inline API key if imported file omitted it
        if not parsed.llm.api_key_inline and config.llm.api_key_inline:
            parsed.llm.api_key_inline = config.llm.api_key_inline

        try:
            await registry.replace_machines(parsed.machines)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        config.schema_version = CURRENT_SCHEMA_VERSION
        config.llm = parsed.llm
        config.callers = parsed.callers
        config.defaults = parsed.defaults
        config.server.public_url = parsed.server.public_url
        config.server.approval_timeout_secs = parsed.server.approval_timeout_secs
        config.server.whisper_model_path = parsed.server.whisper_model_path
        orchestrator.reload_llm_client()
        persisted = _persist_config()

        await events.publish("settings_updated", {"imported": True})
        return {
            "ok": True,
            "persisted": persisted,
            "machines_count": len(config.machines),
            "llm_model": config.llm.model,
        }

    @app.put("/api/v1/settings/machines/{machine_id}/policy")
    async def api_update_machine_policy(
        machine_id: str, body: UpdateMachinePolicyBody
    ) -> dict[str, Any]:
        machine = registry.get_config(machine_id)
        if machine is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        updates = body.model_dump(exclude_none=True)
        for field_name, val in updates.items():
            # Tier 2 invariants: shell & files always stay False
            if machine.tier == 2 and field_name in ("allow_shell", "allow_files"):
                continue
            setattr(machine.policy, field_name, val)
        persisted = _persist_config()
        payload = {
            "ok": True,
            "persisted": persisted,
            "machine_id": machine.id,
            "policy": machine.policy.model_dump(mode="json"),
        }
        await events.publish("settings_updated", payload)
        return payload

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = events.subscribe_raw()
        try:
            # Push initial snapshot immediately
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "payload": {
                        "pending_approvals": [
                            r.model_dump(mode="json")
                            for r in approvals.list_requests(pending_only=True)
                        ],
                        "pending_questions": [
                            q.model_dump(mode="json")
                            for q in questions.list_questions(pending_only=True)
                        ],
                        "tasks": [
                            t.model_dump(mode="json") for t in orchestrator.list_tasks(limit=20)
                        ],
                    },
                }
            )
            while True:
                try:
                    encoded_event = await asyncio.wait_for(queue.get(), timeout=25.0)
                    await websocket.send_text(encoded_event)
                except TimeoutError:
                    # Lightweight heartbeat detects half-open Tailscale/proxy sockets early
                    await websocket.send_text('{"type":"ping"}')
        except (WebSocketDisconnect, Exception):
            pass
        finally:
            events.unsubscribe_raw(queue)

    # ------------------------------------------------------------------
    # Static Frontend (Local Web UI)
    # ------------------------------------------------------------------
    resolved_static = static_dir or default_static_dir()
    if resolved_static.exists() and (resolved_static / "index.html").exists():
        assets_dir = resolved_static / "assets"
        if assets_dir.exists():
            class ImmutableStaticFiles(StaticFiles):
                async def get_response(self, path: str, scope):
                    response = await super().get_response(path, scope)
                    if response.status_code == 200:
                        response.headers.setdefault(
                            "Cache-Control", "public, max-age=31536000, immutable"
                        )
                    return response

            app.mount("/assets", ImmutableStaticFiles(directory=assets_dir), name="assets")

        @app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(resolved_static / "index.html")

        @app.get("/favicon.svg")
        async def serve_favicon_svg() -> Response:
            svg_path = resolved_static / "favicon.svg"
            if svg_path.exists():
                return FileResponse(svg_path, media_type="image/svg+xml")
            return Response(status_code=404)

        @app.get("/favicon.ico")
        async def serve_favicon_ico() -> Response:
            ico_path = resolved_static / "favicon.ico"
            if ico_path.exists():
                return FileResponse(ico_path, media_type="image/x-icon")
            svg_path = resolved_static / "favicon.svg"
            if svg_path.exists():
                return FileResponse(svg_path, media_type="image/svg+xml")
            return Response(status_code=404)

        @app.get("/site.webmanifest")
        async def serve_webmanifest() -> Response:
            mf_path = resolved_static / "site.webmanifest"
            if mf_path.exists():
                return FileResponse(mf_path, media_type="application/manifest+json")
            return Response(status_code=404)
    else:

        @app.get("/")
        async def serve_placeholder() -> JSONResponse:
            return JSONResponse(
                {
                    "service": "cua-fleet",
                    "message": "Frontend not built yet. Run `cd frontend && npm install && npm run build`.",
                    "api": "/api/v1/health",
                    "mcp": "/mcp",
                }
            )

    return app
