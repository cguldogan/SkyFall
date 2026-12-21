"""Lightweight gRPC-Web protobuf codecs for cua.env.v1 ProcessService & FilesystemService.

Enables zero-dependency remote shell (`StartProcess`), file reads (`ReadFile`),
and atomic file writes (`CreateSignedUrl` + `PUT`) against any `cua-spacesd` node
over Tailscale WhoIs or Bearer auth.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field


def _encode_varint(val: int) -> bytes:
    if val < 0:
        # Proto3 int32/int64 two's complement 64-bit varint
        val &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _field_varint(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _field_bytes(field_no: int, data: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(data)) + data


def _field_str(field_no: int, text: str) -> bytes:
    return _field_bytes(field_no, text.encode("utf-8"))


def _grpc_web_frame(payload: bytes) -> bytes:
    return struct.pack(">BI", 0, len(payload)) + payload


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
    raise ValueError("Truncated varint")


def _iter_fields(msg: bytes) -> list[tuple[int, int, int | bytes]]:
    pos = 0
    fields: list[tuple[int, int, int | bytes]] = []
    while pos < len(msg):
        tag, pos = _read_varint(msg, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            v, pos = _read_varint(msg, pos)
            fields.append((field_no, wire_type, v))
        elif wire_type == 2:
            length, pos = _read_varint(msg, pos)
            fields.append((field_no, wire_type, msg[pos : pos + length]))
            pos += length
        elif wire_type == 5:
            fields.append((field_no, wire_type, msg[pos : pos + 4]))
            pos += 4
        elif wire_type == 1:
            fields.append((field_no, wire_type, msg[pos : pos + 8]))
            pos += 8
        else:
            break
    return fields


def iter_grpc_web_frames(data: bytes) -> tuple[list[bytes], dict[str, str]]:
    """Split a gRPC-Web response body into (message_frames, trailers)."""
    pos = 0
    messages: list[bytes] = []
    trailers: dict[str, str] = {}
    while pos + 5 <= len(data):
        flag, length = struct.unpack(">BI", data[pos : pos + 5])
        pos += 5
        frame = data[pos : pos + length]
        pos += length
        if flag == 0:
            messages.append(frame)
        elif flag & 0x80:
            for line in frame.decode("utf-8", errors="replace").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    trailers[k.strip().lower()] = v.strip()
    return messages, trailers


def encode_start_process_request(
    *,
    command: str,
    args: list[str],
    timeout_secs: int = 60,
    kill_on_disconnect: bool = True,
) -> bytes:
    """Encode cua.env.v1.StartProcessRequest as a gRPC-Web frame."""
    cfg = bytearray()
    cfg.extend(_field_str(1, command))
    for arg in args:
        cfg.extend(_field_str(2, arg))
    if timeout_secs > 0:
        # google.protobuf.Duration: field 1 = int64 seconds
        dur = _field_varint(1, timeout_secs)
        cfg.extend(_field_bytes(6, dur))

    req = bytearray()
    req.extend(_field_bytes(1, bytes(cfg)))
    if kill_on_disconnect:
        req.extend(_field_varint(7, 1))
    return _grpc_web_frame(bytes(req))


@dataclass
class ProcessStreamOutcome:
    exit_code: int | None = None
    timed_out: bool = False
    error: str = ""
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    grpc_status: int = 0
    grpc_message: str = ""


def decode_start_process_stream(data: bytes) -> ProcessStreamOutcome:
    """Decode all StartProcessResponse frames from a completed gRPC-Web body."""
    out = ProcessStreamOutcome()
    messages, trailers = iter_grpc_web_frames(data)
    if "grpc-status" in trailers:
        try:
            out.grpc_status = int(trailers["grpc-status"])
        except ValueError:
            pass
    out.grpc_message = trailers.get("grpc-message", "")

    for msg in messages:
        # StartProcessResponse.event = field 1
        for fno, wtype, val in _iter_fields(msg):
            if fno != 1 or wtype != 2 or not isinstance(val, bytes):
                continue
            # ProcessEvent: field 2 = ProcessData, field 3 = ProcessEnd
            for eno, ewtype, eval_ in _iter_fields(val):
                if eno == 2 and ewtype == 2 and isinstance(eval_, bytes):
                    for dno, dwtype, dval in _iter_fields(eval_):
                        if dwtype == 2 and isinstance(dval, bytes):
                            if dno in (2, 4):  # stdout or pty
                                out.stdout.extend(dval)
                            elif dno == 3:  # stderr
                                out.stderr.extend(dval)
                elif eno == 3 and ewtype == 2 and isinstance(eval_, bytes):
                    for end_no, end_wt, end_val in _iter_fields(eval_):
                        if end_no == 1 and end_wt == 0 and isinstance(end_val, int):
                            # signed int32
                            if end_val >= (1 << 31):
                                end_val -= 1 << 32
                            out.exit_code = end_val
                        elif end_no == 3 and end_wt == 0 and isinstance(end_val, int):
                            out.timed_out = bool(end_val)
                        elif end_no == 4 and end_wt == 2 and isinstance(end_val, bytes):
                            out.error = end_val.decode("utf-8", errors="replace")
    return out


def encode_read_file_request(path: str, max_bytes: int = 256 * 1024) -> bytes:
    """Encode cua.env.v1.ReadFileRequest as a gRPC-Web frame."""
    req = bytearray()
    req.extend(_field_str(1, path))
    if max_bytes > 0:
        req.extend(_field_varint(3, max_bytes))
    return _grpc_web_frame(bytes(req))


def decode_read_file_stream(data: bytes) -> tuple[bytes, int, str]:
    """Decode ReadFileResponse frames -> (content_bytes, grpc_status, grpc_message)."""
    messages, trailers = iter_grpc_web_frames(data)
    status = int(trailers.get("grpc-status", "0") or "0")
    gmsg = trailers.get("grpc-message", "")
    buf = bytearray()
    for msg in messages:
        for fno, wtype, val in _iter_fields(msg):
            # ReadFileResponse.chunk = field 2 -> FileChunk.data = field 2
            if fno == 2 and wtype == 2 and isinstance(val, bytes):
                for cno, cwtype, cval in _iter_fields(val):
                    if cno == 2 and cwtype == 2 and isinstance(cval, bytes):
                        buf.extend(cval)
    return bytes(buf), status, gmsg


def encode_create_signed_url_request(
    *,
    path: str,
    method_put: bool = True,
    ttl_secs: int = 120,
    create_parents: bool = True,
) -> bytes:
    """Encode cua.env.v1.CreateSignedUrlRequest as a gRPC-Web frame."""
    req = bytearray()
    req.extend(_field_str(1, path))
    req.extend(_field_varint(2, 2 if method_put else 1))  # 2=PUT, 1=GET
    req.extend(_field_bytes(3, _field_varint(1, ttl_secs)))
    if create_parents and method_put:
        req.extend(_field_varint(7, 1))
    return _grpc_web_frame(bytes(req))


def decode_create_signed_url_response(data: bytes) -> tuple[str | None, int, str]:
    """Decode CreateSignedUrlResponse -> (url_path, grpc_status, grpc_message)."""
    messages, trailers = iter_grpc_web_frames(data)
    status = int(trailers.get("grpc-status", "0") or "0")
    gmsg = trailers.get("grpc-message", "")
    url_path: str | None = None
    for msg in messages:
        for fno, wtype, val in _iter_fields(msg):
            if fno == 1 and wtype == 2 and isinstance(val, bytes):
                url_path = val.decode("utf-8", errors="replace")
    return url_path, status, gmsg
