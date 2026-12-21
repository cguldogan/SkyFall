"""Tier 2 adapter for standalone cua-driver over local stdio or Tailscale SSH.

Hard-forbids shell execution and arbitrary file I/O. On sensitive machines,
cua-driver itself enforces a host-side YAML capability manifest (`bounded` mode).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shlex
import time
from typing import Any

from cua_fleet.adapters.base import NodeAdapter, parse_mcp_tool_result
from cua_fleet.config import MachineConfig
from cua_fleet.models import NodeHealth, ToolOutcome


class DriverStdioAdapter(NodeAdapter):
    """Persistent JSON-RPC stdio client for local or SSH-bridged `cua-driver mcp`."""

    def __init__(self, config: MachineConfig, text_only: bool = False) -> None:
        super().__init__(config)
        self._text_only = text_only
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._req_ids = itertools.count(1)
        self._initialized = False

    def _build_command(self) -> list[str]:
        driver_args = [self.config.cua_driver_path, "mcp"]
        if self.config.windows_socket:
            driver_args.extend(["--socket", self.config.windows_socket])
        if self._text_only:
            driver_args.append("--text-only")
        driver_args.extend(self.config.driver_extra_args)

        if self.config.transport == "local_driver":
            return driver_args

        # Remote Tier 2 sensitive machine over Tailscale SSH
        assert self.config.ssh_target is not None
        if self.config.os == "windows":
            # Windows OpenSSH executes in cmd/PowerShell; join safely without POSIX single quotes
            remote_cmd = " ".join(
                f'"{a}"' if " " in a else a for a in driver_args
            )
        else:
            remote_cmd = " ".join(shlex.quote(a) for a in driver_args)

        return [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-o",
            "ServerAliveInterval=15",
            self.config.ssh_target,
            remote_cmd,
        ]

    async def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.returncode is None and self._initialized:
            return
        await self._restart_locked()

    async def _restart_locked(self) -> None:
        await self._kill_proc()
        cmd = self._build_command()
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,  # allow large base64 screenshots in JSON-RPC lines
        )
        init_resp = await self._rpc_locked(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "cua-fleet", "version": "0.1.0"},
            },
            timeout=15.0,
        )
        if "error" in init_resp:
            await self._kill_proc()
            raise RuntimeError(f"cua-driver initialize failed: {init_resp['error']}")
        # Send notifications/initialized (no response expected)
        assert self._proc.stdin is not None
        notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        self._proc.stdin.write(notif.encode("utf-8"))
        await self._proc.stdin.drain()
        self._initialized = True

    async def _rpc_locked(
        self, method: str, params: dict[str, Any], timeout: float = 60.0
    ) -> dict[str, Any]:
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        req_id = next(self._req_ids)
        line = (
            json.dumps(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
                separators=(",", ":"),
            )
            + "\n"
        )
        self._proc.stdin.write(line.encode("utf-8"))
        await self._proc.stdin.drain()

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"cua-driver RPC '{method}' timed out after {timeout}s")
            raw_line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=remaining)
            if not raw_line:
                stderr_bytes = b""
                if self._proc.stderr is not None:
                    try:
                        stderr_bytes = await asyncio.wait_for(self._proc.stderr.read(4096), timeout=0.5)
                    except Exception:
                        pass
                err_txt = stderr_bytes.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"cua-driver stdio closed unexpectedly. stderr={err_txt}")
            decoded = raw_line.decode("utf-8", errors="replace").strip()
            if not decoded:
                continue
            try:
                msg = json.loads(decoded)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id:
                return msg

    async def _kill_proc(self) -> None:
        self._initialized = False
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except TimeoutError:
                        proc.kill()
                        await proc.wait()
            except Exception:
                pass

    async def health(self) -> NodeHealth:
        started = time.perf_counter()
        async with self._lock:
            try:
                await self._ensure_started()
                resp = await self._rpc_locked("tools/list", {}, timeout=10.0)
                latency_ms = round((time.perf_counter() - started) * 1000, 1)
                tools = (resp.get("result") or {}).get("tools") or []
                tool_names = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
                return NodeHealth(
                    machine_id=self.config.id,
                    online=True,
                    latency_ms=latency_ms,
                    transport=self.config.transport,
                    tier=self.config.tier,
                    viewer_mode="scoped_frames",
                    viewer_url=None,
                    capabilities=["cua_driver_bounded", f"tools:{len(tool_names)}"],
                )
            except Exception as exc:
                await self._kill_proc()
                return NodeHealth(
                    machine_id=self.config.id,
                    online=False,
                    latency_ms=None,
                    transport=self.config.transport,
                    tier=self.config.tier,
                    viewer_mode="scoped_frames",
                    viewer_url=None,
                    capabilities=[],
                    error=str(exc),
                )

    async def call_driver_tool(
        self,
        tool: str,
        arguments: dict[str, Any],
        session_id: str | None = None,
    ) -> ToolOutcome:
        call_args = dict(arguments)
        if session_id and "session" not in call_args:
            call_args["session"] = session_id
        async with self._lock:
            for attempt in range(2):
                try:
                    await self._ensure_started()
                    resp = await self._rpc_locked(
                        "tools/call",
                        {"name": tool, "arguments": call_args},
                        timeout=60.0,
                    )
                    if "error" in resp and resp["error"]:
                        err = resp["error"]
                        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                        return ToolOutcome(ok=False, text=msg, error=msg, raw=resp)
                    return parse_mcp_tool_result(resp.get("result") or {})
                except Exception as exc:
                    await self._kill_proc()
                    if attempt == 1:
                        return ToolOutcome(
                            ok=False,
                            text=f"cua-driver stdio error on '{self.config.id}': {exc}",
                            error=str(exc),
                        )
        return ToolOutcome(ok=False, text="Unreachable adapter failure", error="unreachable")

    async def end_session(self, session_id: str) -> None:
        if not session_id:
            return
        await self.call_driver_tool("end_session", {"session": session_id}, session_id=session_id)

    async def close(self) -> None:
        async with self._lock:
            await self._kill_proc()
