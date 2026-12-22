"""Secure-context reverse proxy for Tier 1 cua-spacesd HTML5 viewers, gRPC-Web, and /media WS.

Why this proxy exists:
1. cua-spacesd's embedded HTML5 viewer requires a Secure Context (`localhost` or `https://`)
   for WebCodecs H.264 decoding and clipboard sync.
2. cua-spacesd sets `CSP: frame-ancestors 'none'`; rewriting that to `'self'` on our
   same-origin proxy lets the Local Web UI embed live viewers directly in an iframe.
3. Node env tokens stay server-side and are never leaked to browser JS.
4. Tier 2 sensitive machines are strictly rejected here (HTTP 403).
"""

from __future__ import annotations

import asyncio
import re
import struct
from collections.abc import Iterable

import httpx
import websockets
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from starlette.responses import RedirectResponse, StreamingResponse

from cua_fleet.config import MachineConfig

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}

_FRAME_ANCESTORS_RE = re.compile(r"frame-ancestors\s+'none'", re.IGNORECASE)


def rewrite_csp_for_embed(csp: str) -> str:
    """Allow same-origin iframe embedding for the local cua-fleet Web UI."""
    return _FRAME_ANCESTORS_RE.sub("frame-ancestors 'self'", csp)


def encode_create_viewer_ticket_grpc_web(*, view_only: bool = False, clipboard: bool = True) -> bytes:
    """Encode a gRPC-Web frame for cua.env.v1.SystemService/CreateViewerTicket.

    CreateViewerTicketRequest:
      field 2 (policy): 1 = VIEW_ONLY, 3 = ALLOW_ACTIVATION
      field 3 (clipboard): bool
    """
    policy_val = 1 if view_only else 3
    payload = bytearray([0x10, policy_val])
    if clipboard and not view_only:
        payload.extend([0x18, 0x01])
    return struct.pack(">BI", 0, len(payload)) + bytes(payload)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated varint in protobuf payload")


def decode_viewer_ticket_grpc_web(data: bytes) -> tuple[str | None, str | None]:
    """Decode (ticket, viewer_path) from a gRPC-Web CreateViewerTicketResponse."""
    pos = 0
    ticket: str | None = None
    viewer_path: str | None = None
    while pos + 5 <= len(data):
        flag, length = struct.unpack(">BI", data[pos : pos + 5])
        pos += 5
        frame = data[pos : pos + length]
        pos += length
        if flag != 0:
            continue
        i = 0
        while i < len(frame):
            tag, i = _read_varint(frame, i)
            field_no = tag >> 3
            wire_type = tag & 0x07
            if wire_type == 0:
                _, i = _read_varint(frame, i)
            elif wire_type == 2:
                slen, i = _read_varint(frame, i)
                raw = frame[i : i + slen]
                i += slen
                if field_no == 1:
                    ticket = raw.decode("utf-8", errors="replace")
                elif field_no == 3:
                    viewer_path = raw.decode("utf-8", errors="replace")
            elif wire_type == 5:
                i += 4
            elif wire_type == 1:
                i += 8
            else:
                break
    return ticket, viewer_path


def build_proxy_router(get_machine) -> APIRouter:
    router = APIRouter()
    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=6.0, read=120.0, write=60.0, pool=10.0),
        limits=httpx.Limits(
            max_connections=100,
            max_keepalive_connections=30,
            keepalive_expiry=60.0,
        ),
        follow_redirects=False,
    )
    router.http_client = http_client  # type: ignore[attr-defined]

    def _require_spacesd_machine(machine_id: str) -> MachineConfig:
        machine: MachineConfig | None = get_machine(machine_id)
        if machine is None:
            raise HTTPException(status_code=404, detail=f"Unknown machine '{machine_id}'")
        if machine.tier == 2 or machine.transport != "spacesd":
            raise HTTPException(
                status_code=403,
                detail=f"Live spacesd viewer proxy is disabled for Tier {machine.tier} machine '{machine_id}'",
            )
        return machine

    @router.get("/proxy/{machine_id}/open")
    async def open_viewer(machine_id: str, view_only: bool = False) -> Response:
        """Mint a scoped viewer ticket via gRPC-Web CreateViewerTicket and redirect to /viewer/#ticket=..."""
        machine = _require_spacesd_machine(machine_id)
        headers: dict[str, str] = {
            "Content-Type": "application/grpc-web+proto",
            "Accept": "application/grpc-web+proto",
            "X-Grpc-Web": "1",
        }
        token = machine.resolve_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        body = encode_create_viewer_ticket_grpc_web(view_only=view_only, clipboard=not view_only)
        try:
            resp = await http_client.post(
                f"{machine.spacesd_base_url}/cua.env.v1.SystemService/CreateViewerTicket",
                headers=headers,
                content=body,
            )
            resp.raise_for_status()
            ticket, viewer_path = decode_viewer_ticket_grpc_web(resp.content)
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to mint viewer ticket from '{machine_id}': {exc}",
            ) from exc

        if viewer_path:
            target = f"/proxy/{machine_id}/{viewer_path.lstrip('/')}"
        elif ticket:
            target = f"/proxy/{machine_id}/viewer/#ticket={ticket}"
        else:
            target = f"/proxy/{machine_id}/viewer/"
        return RedirectResponse(url=target, status_code=302)

    @router.api_route(
        "/proxy/{machine_id}/{rest:path}",
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
    )
    async def proxy_http(machine_id: str, rest: str, request: Request) -> Response:
        machine = _require_spacesd_machine(machine_id)
        upstream_url = f"{machine.spacesd_base_url}/{rest}"
        if request.url.query:
            upstream_url = f"{upstream_url}?{request.url.query}"

        forward_headers: dict[str, str] = {}
        has_viewer_ticket = False
        for key, value in request.headers.items():
            low = key.lower()
            if low in HOP_BY_HOP or low == "cookie":
                continue
            if low == "x-cua-env-authorization":
                has_viewer_ticket = True
                forward_headers[key] = value
                continue
            if low == "authorization":
                continue
            forward_headers[key] = value

        if not has_viewer_ticket:
            token = machine.resolve_token()
            if token:
                forward_headers["Authorization"] = f"Bearer {token}"

        body = await request.body()
        try:
            upstream_req = http_client.build_request(
                method=request.method,
                url=upstream_url,
                headers=forward_headers,
                content=body,
            )
            upstream_resp = await http_client.send(upstream_req, stream=True)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Upstream spacesd unreachable: {exc}") from exc

        resp_headers: dict[str, str] = {}
        for key, value in upstream_resp.headers.items():
            low = key.lower()
            if low in HOP_BY_HOP:
                continue
            if low == "content-security-policy":
                value = rewrite_csp_for_embed(value)
            elif low == "location" and value.startswith("/"):
                # Keep relative redirects (e.g. /viewer -> /viewer/) inside /proxy/<machine_id>
                value = f"/proxy/{machine_id}{value}"
            resp_headers[key] = value

        async def _iter_bytes():
            try:
                async for chunk in upstream_resp.aiter_bytes(chunk_size=65536):
                    yield chunk
            finally:
                await upstream_resp.aclose()

        return StreamingResponse(
            _iter_bytes(),
            status_code=upstream_resp.status_code,
            headers=resp_headers,
            media_type=upstream_resp.headers.get("content-type"),
        )

    @router.websocket("/proxy/{machine_id}/{rest:path}")
    async def proxy_ws(machine_id: str, rest: str, websocket: WebSocket) -> None:
        try:
            machine = _require_spacesd_machine(machine_id)
        except HTTPException:
            await websocket.close(code=1008)
            return

        ws_scheme = "wss" if machine.scheme == "https" else "ws"
        upstream_url = f"{ws_scheme}://{machine.host}:{machine.port}/{rest}"
        if websocket.url.query:
            upstream_url = f"{upstream_url}?{websocket.url.query}"

        raw_proto = websocket.headers.get("sec-websocket-protocol", "")
        subprotocols: list[str] = [p.strip() for p in raw_proto.split(",") if p.strip()]
        extra_headers: dict[str, str] = {}
        token = machine.resolve_token()
        if token:
            extra_headers["Authorization"] = f"Bearer {token}"

        try:
            # Disable permessage-deflate: /media carries pre-compressed H.264 frames,
            # so zlib compression only burns CPU and adds frame latency.
            upstream = await websockets.connect(
                upstream_url,
                additional_headers=extra_headers,
                subprotocols=subprotocols or None,  # type: ignore[arg-type]
                max_size=32 * 1024 * 1024,
                compression=None,
                ping_interval=20,
                ping_timeout=20,
                write_limit=1024 * 1024,
            )
        except Exception:
            await websocket.close(code=1011)
            return

        accepted_proto = upstream.subprotocol
        await websocket.accept(subprotocol=accepted_proto)

        async def client_to_upstream() -> None:
            try:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    if msg.get("bytes") is not None:
                        await upstream.send(msg["bytes"])
                    elif msg.get("text") is not None:
                        await upstream.send(msg["text"])
            except WebSocketDisconnect:
                pass
            finally:
                try:
                    await upstream.close()
                except Exception:
                    pass

        async def upstream_to_client() -> None:
            try:
                async for msg in upstream:
                    if isinstance(msg, bytes):
                        await websocket.send_bytes(msg)
                    else:
                        await websocket.send_text(msg)
            except Exception:
                pass
            finally:
                try:
                    await websocket.close()
                except Exception:
                    pass

        tasks: Iterable[asyncio.Task] = [
            asyncio.create_task(client_to_upstream()),
            asyncio.create_task(upstream_to_client()),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            _ = task.exception() if not task.cancelled() else None

    return router
