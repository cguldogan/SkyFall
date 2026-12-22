"""Tier 1 adapter for machines running cua-spacesd on port 3211 (Tailscale or LAN)."""

from __future__ import annotations

import asyncio
import base64
import itertools
import time
import uuid
from typing import Any
from urllib.parse import unquote

import httpx

from cua_fleet.adapters.base import NodeAdapter, TierViolationError, parse_mcp_tool_result
from cua_fleet.adapters.grpc_web import (
    decode_create_signed_url_response,
    decode_read_file_stream,
    decode_start_process_stream,
    encode_create_signed_url_request,
    encode_read_file_request,
    encode_start_process_request,
)
from cua_fleet.config import MachineConfig
from cua_fleet.models import NodeHealth, ShellResult, ToolOutcome


class SpacesdAdapter(NodeAdapter):
    """Connects to cua-spacesd over HTTP (/health, Streamable-HTTP /mcp) and optional cua SDK / SSH."""

    def __init__(self, config: MachineConfig) -> None:
        super().__init__(config)
        self._client = httpx.AsyncClient(
            base_url=config.spacesd_base_url,
            timeout=httpx.Timeout(connect=6.0, read=90.0, write=30.0, pool=10.0),
        )
        self._mcp_session_id: str | None = None
        self._init_lock = asyncio.Lock()
        self._req_ids = itertools.count(1)

    def _auth_headers(self, agent_session: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        token = self.config.resolve_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if agent_session:
            # Keep one presence cursor per agent run (see cua-spacesd http/mcp.rs)
            safe_session = "".join(
                ch for ch in agent_session if ch.isalnum() or ch in "._:-"
            )[:64]
            if safe_session:
                headers["X-Cua-Agent-Session"] = safe_session
        if self._mcp_session_id:
            headers["Mcp-Session-Id"] = self._mcp_session_id
        return headers

    async def health(self) -> NodeHealth:
        started = time.perf_counter()
        try:
            resp = await self._client.get("/health", timeout=4.0)
            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            online = resp.status_code in (200, 204)
            caps = ["cua_driver_mcp", "html5_viewer"]
            if self.config.policy.allow_shell:
                caps.append("shell")
            if self.config.policy.allow_files:
                caps.append("files")
            return NodeHealth(
                machine_id=self.config.id,
                online=online,
                latency_ms=latency_ms,
                transport="spacesd",
                tier=self.config.tier,
                viewer_mode="spacesd_iframe",
                viewer_url=f"/proxy/{self.config.id}/viewer/",
                capabilities=caps,
                error=None if online else f"HTTP {resp.status_code}",
            )
        except Exception as exc:
            err_msg = str(exc).strip() or type(exc).__name__
            return NodeHealth(
                machine_id=self.config.id,
                online=False,
                latency_ms=None,
                transport="spacesd",
                tier=self.config.tier,
                viewer_mode="spacesd_iframe",
                viewer_url=f"/proxy/{self.config.id}/viewer/",
                capabilities=[],
                error=err_msg,
            )

    async def _ensure_mcp_initialized(self, agent_session: str | None = None) -> None:
        if self._mcp_session_id is not None:
            return
        async with self._init_lock:
            if self._mcp_session_id is not None:
                return
            payload = {
                "jsonrpc": "2.0",
                "id": next(self._req_ids),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "cua-fleet", "version": "0.1.0"},
                },
            }
            resp = await self._client.post(
                "/mcp",
                json=payload,
                headers=self._auth_headers(agent_session),
            )
            resp.raise_for_status()
            sid = resp.headers.get("mcp-session-id")
            if sid:
                self._mcp_session_id = sid
            # Fire initialized notification
            await self._client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self._auth_headers(agent_session),
            )

    async def call_driver_tool(
        self,
        tool: str,
        arguments: dict[str, Any],
        session_id: str | None = None,
    ) -> ToolOutcome:
        try:
            await self._ensure_mcp_initialized(session_id)
            call_args = dict(arguments)
            if session_id and "session" not in call_args:
                call_args["session"] = session_id
            payload = {
                "jsonrpc": "2.0",
                "id": next(self._req_ids),
                "method": "tools/call",
                "params": {"name": tool, "arguments": call_args},
            }
            resp = await self._client.post(
                "/mcp",
                json=payload,
                headers=self._auth_headers(session_id),
            )
            if resp.status_code in (400, 404) and self._mcp_session_id:
                # Session expired on spacesd restart; re-initialize once
                self._mcp_session_id = None
                await self._ensure_mcp_initialized(session_id)
                resp = await self._client.post(
                    "/mcp",
                    json=payload,
                    headers=self._auth_headers(session_id),
                )
            resp.raise_for_status()
            data = resp.json()
            if "error" in data and data["error"]:
                err = data["error"]
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                return ToolOutcome(ok=False, text=msg, error=msg, raw=data)
            result = data.get("result") or {}
            return parse_mcp_tool_result(result)
        except Exception as exc:
            return ToolOutcome(ok=False, text=f"spacesd MCP error: {exc}", error=str(exc))

    async def end_session(self, session_id: str) -> None:
        if not session_id:
            return
        headers = self._auth_headers(session_id)
        # Per cua-spacesd http/mcp.rs: DELETE /mcp with X-Cua-Agent-Session and NO Mcp-Session-Id
        # ends the entire agent run and removes its cursor from presence.
        headers.pop("Mcp-Session-Id", None)
        try:
            await self._client.delete("/mcp", headers=headers, timeout=5.0)
        except Exception:
            pass

    def _grpc_web_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/grpc-web+proto",
            "Accept": "application/grpc-web+proto",
            "X-Grpc-Web": "1",
        }
        token = self.config.resolve_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def run_shell(self, command: str, timeout_secs: int = 60) -> ShellResult:
        if not self.config.policy.allow_shell:
            raise TierViolationError(f"Shell disabled by policy on '{self.config.id}'")
        # Stay safely below cua-spacesd's 300s idle driver session TTL
        capped_timeout = max(1, min(240, int(timeout_secs)))
        if self.config.os == "windows":
            prelude = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$ProgressPreference = 'SilentlyContinue';\n"
            )
            encoded = base64.b64encode((prelude + command).encode("utf-16le")).decode("ascii")
            shell_bin = "powershell.exe"
            shell_args = [
                "-NoProfile",
                "-NonInteractive",
                "-InputFormat",
                "None",
                "-OutputFormat",
                "Text",
                "-EncodedCommand",
                encoded,
            ]
        else:
            shell_bin = "/bin/sh"
            shell_args = ["-lc", command]

        body = encode_start_process_request(
            command=shell_bin,
            args=shell_args,
            timeout_secs=capped_timeout,
            kill_on_disconnect=True,
        )
        try:
            resp = await self._client.post(
                "/cua.env.v1.ProcessService/StartProcess",
                headers=self._grpc_web_headers(),
                content=body,
                timeout=float(capped_timeout) + 15.0,
            )
            resp.raise_for_status()
            parsed = decode_start_process_stream(resp.content)
            if parsed.grpc_status != 0:
                return ShellResult(
                    ok=False,
                    returncode=parsed.grpc_status,
                    stdout=parsed.stdout.decode("utf-8", errors="replace"),
                    stderr=unquote(parsed.grpc_message) or f"gRPC status {parsed.grpc_status}",
                )
            if parsed.error:
                return ShellResult(
                    ok=False,
                    returncode=1,
                    stdout=parsed.stdout.decode("utf-8", errors="replace"),
                    stderr=parsed.error,
                )
            if parsed.timed_out:
                return ShellResult(
                    ok=False,
                    returncode=124,
                    stdout=parsed.stdout.decode("utf-8", errors="replace"),
                    stderr=(
                        parsed.stderr.decode("utf-8", errors="replace")
                        + f"\nCommand timed out after {capped_timeout}s"
                    ).strip(),
                )
            rc = 0 if parsed.exit_code is None else parsed.exit_code
            return ShellResult(
                ok=rc == 0,
                returncode=rc,
                stdout=parsed.stdout.decode("utf-8", errors="replace"),
                stderr=parsed.stderr.decode("utf-8", errors="replace"),
            )
        except Exception as exc:
            return ShellResult(ok=False, returncode=1, stderr=f"spacesd ProcessService error: {exc}")

    async def run_shell_background(self, command: str) -> ShellResult:
        """Deterministically launch a detached shell script with log files (zero LLM quoting)."""
        if not self.config.policy.allow_shell:
            raise TierViolationError(f"Shell disabled by policy on '{self.config.id}'")
        job_id = uuid.uuid4().hex[:8]
        cmd_b64 = base64.b64encode(command.encode("utf-8")).decode("ascii")
        if self.config.os == "windows":
            launcher = (
                f"$job = 'cua-bg-{job_id}';\n"
                f"$script = Join-Path $env:TEMP \"$job.ps1\";\n"
                f"$outLog = Join-Path $env:TEMP \"$job.out.log\";\n"
                f"$errLog = Join-Path $env:TEMP \"$job.err.log\";\n"
                f"$prelude = \"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                f"$OutputEncoding = [System.Text.Encoding]::UTF8; "
                f"$ProgressPreference = 'SilentlyContinue';`n\";\n"
                f"$body = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{cmd_b64}'));\n"
                f"[System.IO.File]::WriteAllText($script, $prelude + $body, (New-Object System.Text.UTF8Encoding($false)));\n"
                f"$p = Start-Process -FilePath 'powershell.exe' "
                f"-ArgumentList @('-NoProfile','-NonInteractive','-InputFormat','None','-OutputFormat','Text','-File',$script) "
                f"-RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden -PassThru;\n"
                f"[pscustomobject]@{{ job_id=$job; pid=$p.Id; log_path=$outLog; stderr_path=$errLog; script_path=$script }} | ConvertTo-Json -Compress"
            )
        else:
            launcher = (
                f"JOB='cua-bg-{job_id}'; "
                f"SCRIPT=\"/tmp/$JOB.sh\"; LOG=\"/tmp/$JOB.log\"; "
                f"printf '%s' '{cmd_b64}' | base64 -d > \"$SCRIPT\" && chmod +x \"$SCRIPT\" && "
                f"nohup /bin/sh \"$SCRIPT\" >\"$LOG\" 2>&1 </dev/null & "
                f"PID=$!; "
                f"printf '{{\"job_id\":\"%s\",\"pid\":%s,\"log_path\":\"%s\",\"script_path\":\"%s\"}}\\n' \"$JOB\" \"$PID\" \"$LOG\" \"$SCRIPT\""
            )
        return await self.run_shell(launcher, timeout_secs=20)

    async def read_file(self, path: str) -> str:
        if not self.config.policy.allow_files:
            raise TierViolationError(f"File access disabled by policy on '{self.config.id}'")
        resp = await self._client.post(
            "/cua.env.v1.FilesystemService/ReadFile",
            headers=self._grpc_web_headers(),
            content=encode_read_file_request(path),
            timeout=30.0,
        )
        resp.raise_for_status()
        content, status, gmsg = decode_read_file_stream(resp.content)
        if status != 0:
            raise RuntimeError(unquote(gmsg) or f"ReadFile failed with gRPC status {status}")
        return content.decode("utf-8", errors="replace")

    async def write_file(self, path: str, content: str) -> None:
        if not self.config.policy.allow_files:
            raise TierViolationError(f"File access disabled by policy on '{self.config.id}'")
        resp = await self._client.post(
            "/cua.env.v1.FilesystemService/CreateSignedUrl",
            headers=self._grpc_web_headers(),
            content=encode_create_signed_url_request(path=path, method_put=True, create_parents=True),
            timeout=15.0,
        )
        resp.raise_for_status()
        url_path, status, gmsg = decode_create_signed_url_response(resp.content)
        if status != 0 or not url_path:
            raise RuntimeError(unquote(gmsg) or f"CreateSignedUrl failed (status {status})")
        put_resp = await self._client.put(
            url_path,
            content=content.encode("utf-8"),
            timeout=30.0,
        )
        put_resp.raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
