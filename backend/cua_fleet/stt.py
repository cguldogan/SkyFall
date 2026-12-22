"""Local offline Speech-to-Text backed by whisper.cpp (whisper-server / whisper-cli).

Works with every browser (Brave, Chrome, Arc, Firefox, Safari, Edge) via MediaRecorder
without relying on Google's Web Speech cloud backend or consuming LLM tokens.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import socket
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

_MAX_AUDIO_BYTES = 25 * 1024 * 1024
_BLANK_AUDIO_RE = re.compile(r"\[(?:BLANK_AUDIO|MUSIC|NOISE|SILENCE|INAUDIBLE)\]", re.IGNORECASE)

_MIME_TO_EXT = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/flac": ".flac",
}


def _clean_transcript(text: str) -> str:
    cleaned = _BLANK_AUDIO_RE.sub("", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _discover_whisper_model(configured_path: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if configured_path:
        candidates.append(Path(configured_path).expanduser())
    for env_key in ("SKYFALL_WHISPER_MODEL", "CUA_FLEET_WHISPER_MODEL", "WHISPER_MODEL_PATH"):
        val = os.environ.get(env_key)
        if val:
            candidates.append(Path(val).expanduser())

    for p in candidates:
        if p.is_file():
            return p

    # Scan standard local model directories
    search_dirs = [
        Path.home() / ".local" / "share" / "whisper",
        Path.home() / ".cache" / "whisper",
        Path("/opt/homebrew/share/whisper-cpp"),
        Path("/usr/local/share/whisper-cpp"),
    ]
    for directory in search_dirs:
        if directory.is_dir():
            matches = sorted(directory.glob("ggml-*.bin"))
            if matches:
                return matches[0]
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _ext_for_content_type(content_type: str | None) -> str:
    base = (content_type or "audio/webm").split(";", 1)[0].strip().lower()
    return _MIME_TO_EXT.get(base, ".webm")


class LocalWhisperSTT:
    """Lazy-started local whisper.cpp transcription service (whisper-server or whisper-cli)."""

    def __init__(self, *, model_path: str | None = None) -> None:
        self._model_path = _discover_whisper_model(model_path)
        self._server_bin = shutil.which("whisper-server")
        self._cli_bin = shutil.which("whisper-cli")
        self._ffmpeg_bin = shutil.which("ffmpeg")

        self._proc: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._start_lock = asyncio.Lock()
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=60.0, write=30.0, pool=10.0))

    @property
    def available(self) -> bool:
        if self._model_path is None:
            return False
        if self._server_bin and self._ffmpeg_bin:
            return True
        if self._cli_bin and self._ffmpeg_bin:
            return True
        return False

    @property
    def engine_name(self) -> str | None:
        if not self.available:
            return None
        if self._server_bin:
            return "whisper-server"
        return "whisper-cli"

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "engine": self.engine_name,
            "model": self._model_path.name if self._model_path else None,
        }

    async def _ensure_server_running(self) -> str:
        """Lazy-start a warm localhost whisper-server so repeat dictations finish in ~200ms."""
        if self._proc is not None and self._proc.returncode is None and self._port is not None:
            return f"http://127.0.0.1:{self._port}"

        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None and self._port is not None:
                return f"http://127.0.0.1:{self._port}"

            assert self._server_bin is not None
            assert self._model_path is not None
            port = _pick_free_port()
            if self._tmp_dir is None:
                self._tmp_dir = tempfile.TemporaryDirectory(prefix="skyfall-stt-")

            self._proc = await asyncio.create_subprocess_exec(
                self._server_bin,
                "-m",
                str(self._model_path),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--convert",
                "--tmp-dir",
                self._tmp_dir.name,
                "--no-timestamps",
                "-sns",
                "-l",
                "auto",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            self._port = port
            base_url = f"http://127.0.0.1:{port}"

            # Poll until whisper-server finishes loading the Metal/CPU model (up to 25s)
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                if self._proc.returncode is not None:
                    raise RuntimeError(
                        f"whisper-server exited early with code {self._proc.returncode}"
                    )
                try:
                    resp = await self._http.get(f"{base_url}/", timeout=1.0)
                    if resp.status_code < 500:
                        return base_url
                except Exception:
                    pass
                await asyncio.sleep(0.2)

            raise RuntimeError("Timed out waiting for local whisper-server to load model")

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str = "audio/webm",
        language: str = "auto",
    ) -> dict[str, Any]:
        if not self.available or self._model_path is None:
            raise RuntimeError(
                "Local Whisper STT is not configured (requires whisper-server/whisper-cli, ffmpeg, and a ggml-*.bin model)."
            )
        if not audio_bytes:
            return {"ok": True, "text": "", "duration_ms": 0.0, "engine": self.engine_name}
        if len(audio_bytes) > _MAX_AUDIO_BYTES:
            raise ValueError("Audio clip exceeds 25 MB limit")

        started = time.perf_counter()
        ext = _ext_for_content_type(content_type)
        lang = (language or "auto").strip() or "auto"

        if self._server_bin:
            base_url = await self._ensure_server_running()
            files = {"file": (f"clip{ext}", audio_bytes, content_type.split(";", 1)[0])}
            data = {
                "response_format": "json",
                "temperature": "0.0",
                "language": lang,
            }
            resp = await self._http.post(f"{base_url}/inference", files=files, data=data)
            resp.raise_for_status()
            payload = resp.json()
            text = _clean_transcript(str(payload.get("text") or ""))
            return {
                "ok": True,
                "text": text,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "engine": "whisper-server",
            }

        # Fallback: one-shot ffmpeg -> whisper-cli
        assert self._cli_bin is not None
        assert self._ffmpeg_bin is not None
        with tempfile.TemporaryDirectory(prefix="skyfall-stt-cli-") as tmp:
            in_path = Path(tmp) / f"input{ext}"
            wav_path = Path(tmp) / "input.wav"
            in_path.write_bytes(audio_bytes)

            ff = await asyncio.create_subprocess_exec(
                self._ffmpeg_bin,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(in_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, ff_err = await ff.communicate()
            if ff.returncode != 0:
                raise RuntimeError(f"ffmpeg conversion failed: {ff_err.decode('utf-8', errors='replace')[:200]}")

            wh = await asyncio.create_subprocess_exec(
                self._cli_bin,
                "-m",
                str(self._model_path),
                "-f",
                str(wav_path),
                "-nt",
                "--no-prints",
                "-sns",
                "-l",
                lang,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            wh_out, wh_err = await wh.communicate()
            if wh.returncode != 0:
                raise RuntimeError(f"whisper-cli failed: {wh_err.decode('utf-8', errors='replace')[:200]}")
            text = _clean_transcript(wh_out.decode("utf-8", errors="replace"))
            return {
                "ok": True,
                "text": text,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "engine": "whisper-cli",
            }

    async def close(self) -> None:
        await self._http.aclose()
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None
