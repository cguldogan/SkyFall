"""Configuration schema and loader for cua-fleet."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

CURRENT_SCHEMA_VERSION = 1


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8490
    public_url: str | None = None
    audit_log_path: str = "~/.local/share/cua-fleet/audit.jsonl"
    approval_timeout_secs: int = 300
    whisper_model_path: str | None = None

    @property
    def expanded_audit_path(self) -> Path:
        return Path(self.audit_log_path).expanduser()

    @property
    def effective_public_url(self) -> str:
        if self.public_url:
            return self.public_url.rstrip("/")
        return f"http://{self.host}:{self.port}"


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    base_url: str = "http://127.0.0.1:11434/v1"
    api_key_env: str = "CUA_FLEET_LLM_API_KEY"
    api_key_fallback: str = "local-no-key-required"
    api_key_inline: str | None = None
    model: str = "qwen2.5:14b"
    context_window: int = 128_000
    vision: bool = False
    temperature: float = 0.2
    max_tokens: int = 4096
    max_steps: int = 100
    max_retained_screenshots: int = 2
    default_max_elements: int = 100
    default_max_depth: int = 6
    compact_threshold_ratio: float = 0.7
    compact_max_messages: int = 36
    system_prompt: str | None = None

    @property
    def api_key(self) -> str:
        if self.api_key_inline:
            return self.api_key_inline
        return os.environ.get(self.api_key_env) or self.api_key_fallback

    @property
    def api_key_source(self) -> Literal["inline", "env", "fallback"]:
        if self.api_key_inline:
            return "inline"
        if os.environ.get(self.api_key_env):
            return "env"
        return "fallback"


class CallerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    description: str = ""
    token_env: str | None = None
    token: str | None = None
    tailscale_logins: list[str] = Field(default_factory=list)
    allowed_machines: list[str] = Field(default_factory=list)
    can_delegate: bool = True
    can_call_direct_tools: bool = True

    def resolve_token(self) -> str | None:
        if self.token:
            return self.token
        if self.token_env:
            return os.environ.get(self.token_env)
        return None


class MachinePolicy(BaseModel):
    model_config = ConfigDict(extra="ignore")

    allow_shell: bool = False
    allow_files: bool = False
    allow_foreground: bool = False
    require_approval_for_shell: bool = True
    require_approval_for_foreground: bool = True
    require_approval_for_actions: bool = False
    allowed_apps: list[str] = Field(default_factory=list)
    denied_apps: list[str] = Field(default_factory=list)
    denied_paths: list[str] = Field(default_factory=list)


class MachineConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    os: Literal["macos", "windows", "linux"]
    tier: Literal[1, 2, 3] = 1
    transport: Literal["spacesd", "ssh_driver", "local_driver"] = "spacesd"
    host: str | None = None
    port: int = 3211
    scheme: Literal["http", "https"] = "http"
    token_env: str | None = None
    token: str | None = None
    ssh_target: str | None = None
    cua_driver_path: str = "cua-driver"
    windows_socket: str | None = None
    driver_extra_args: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    description: str = ""
    allowed_callers: list[str] = Field(default_factory=list)
    policy: MachinePolicy = Field(default_factory=MachinePolicy)

    @model_validator(mode="after")
    def _enforce_tier_invariants(self) -> MachineConfig:
        # Tier 2 sensitive machines never permit remote shell or arbitrary file I/O
        if self.tier == 2:
            self.policy.allow_shell = False
            self.policy.allow_files = False
        if self.transport == "spacesd" and not self.host:
            raise ValueError(f"Machine '{self.id}' with spacesd transport requires 'host'")
        if self.transport == "ssh_driver" and not self.ssh_target:
            raise ValueError(f"Machine '{self.id}' with ssh_driver transport requires 'ssh_target'")
        return self

    def resolve_token(self) -> str | None:
        if self.token:
            return self.token
        if self.token_env:
            return os.environ.get(self.token_env)
        return None

    @property
    def spacesd_base_url(self) -> str:
        if not self.host:
            raise ValueError(f"Machine '{self.id}' has no host")
        return f"{self.scheme}://{self.host}:{self.port}"


class DefaultsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    risky_shell_patterns: list[str] = Field(
        default_factory=lambda: [
            r"(^|\s)rm\s+-[a-zA-Z]*r",
            r"(^|\s)sudo(\s|$)",
            r"(^|\s)(shutdown|reboot|halt|poweroff)(\s|$)",
            r"curl\s+.*\|\s*(sh|bash)",
            r"wget\s+.*\|\s*(sh|bash)",
            r"(^|\s)(mkfs|dd|diskutil\s+erase)",
            r"chmod\s+777",
            r"(^|\s)killall(\s|$)",
            # Windows destructive & obfuscated PowerShell patterns
            r"\bRemove-Item\b[^\n]*-(?:Recurse|r)\b",
            r"\b(?:Stop|Restart)-Computer\b",
            r"\bFormat-(?:Volume|Disk)\b",
            r"\bClear-Disk\b",
            r"\breg(?:\.exe)?\s+delete\b",
            r"\b(?:irm|Invoke-RestMethod|iwr|Invoke-WebRequest)\b[^\n]*\|\s*(?:iex|Invoke-Expression)\b",
            r"\b(?:iex|Invoke-Expression)\b",
            r"(?:^|\s)-(?:e|en|enc|enco|encodedcommand)\b",
        ]
    )
    denied_paths: list[str] = Field(
        default_factory=lambda: [
            "~/.ssh",
            "~/.aws",
            "~/.gnupg",
            "~/.cua/spaces-credentials.json",
            "/etc/shadow",
        ]
    )


class FleetConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: int = CURRENT_SCHEMA_VERSION
    server: ServerConfig = Field(default_factory=ServerConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    callers: list[CallerConfig] = Field(default_factory=list)
    defaults: DefaultsConfig = Field(default_factory=DefaultsConfig)
    machines: list[MachineConfig] = Field(default_factory=list)

    def get_machine(self, machine_id: str) -> MachineConfig | None:
        for m in self.machines:
            if m.id == machine_id:
                return m
        return None

    def get_caller(self, caller_id: str) -> CallerConfig | None:
        for c in self.callers:
            if c.id == caller_id:
                return c
        return None


def detect_host_os(platform_name: str | None = None) -> Literal["macos", "windows", "linux"]:
    plat = (platform_name or sys.platform).lower()
    if plat == "darwin":
        return "macos"
    if plat.startswith("win"):
        return "windows"
    return "linux"


def build_starter_config(platform_name: str | None = None) -> FleetConfig:
    """Create a clean, OS-appropriate first-run configuration with zero personal defaults."""
    host_os = detect_host_os(platform_name)
    os_title = {"macos": "Mac", "windows": "Windows PC", "linux": "Linux Machine"}[host_os]
    denied_apps = (
        [
            "com.agilebits.onepassword7",
            "com.1password.1password",
            "com.apple.keychainaccess",
            "com.apple.systempreferences",
        ]
        if host_os == "macos"
        else []
    )

    return FleetConfig(
        schema_version=CURRENT_SCHEMA_VERSION,
        server=ServerConfig(),
        llm=LLMConfig(),
        callers=[
            CallerConfig(
                id="local-dev-agent",
                description="External MCP/REST agents on your local network",
                token_env="CUA_FLEET_AGENT_TOKEN",
            )
        ],
        defaults=DefaultsConfig(),
        machines=[
            MachineConfig(
                id="local-host",
                name=f"This {os_title} (Local)",
                os=host_os,
                tier=2,
                transport="local_driver",
                cua_driver_path="cua-driver",
                tags=[host_os, "local"],
                description="Local machine hosting SkyFall (Tier 2 bounded cua-driver).",
                policy=MachinePolicy(
                    allow_shell=False,
                    allow_files=False,
                    allow_foreground=False,
                    require_approval_for_actions=True,
                    denied_apps=denied_apps,
                ),
            )
        ],
    )


def migrate_raw_config(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Upgrade older fleet.yaml payloads in-memory without dropping user settings."""
    if not isinstance(raw, dict):
        return {}, False
    migrated = dict(raw)
    changed = False
    version = migrated.get("schema_version")
    if not isinstance(version, int) or version < 1:
        migrated["schema_version"] = CURRENT_SCHEMA_VERSION
        changed = True
    return migrated, changed


def dump_config_yaml(config: FleetConfig, *, include_secrets: bool = True) -> str:
    """Serialize FleetConfig to clean YAML. Optionally strips inline secrets for export."""
    data = config.model_dump(mode="json", exclude_none=True)
    data["schema_version"] = CURRENT_SCHEMA_VERSION
    for m in data.get("machines", []):
        if m.get("token_env") or not include_secrets:
            m.pop("token", None)
    for c in data.get("callers", []):
        if c.get("token_env") or not include_secrets:
            c.pop("token", None)
    if not include_secrets and isinstance(data.get("llm"), dict):
        data["llm"].pop("api_key_inline", None)
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def save_config_atomic(
    config: FleetConfig,
    path: str | Path,
    *,
    create_backup: bool = True,
) -> None:
    """Persist FleetConfig atomically with an automatic .bak backup before overwriting."""
    dst = Path(path).expanduser()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if create_backup and dst.exists():
        bak = dst.with_name(f"{dst.name}.bak")
        shutil.copyfile(dst, bak)

    content = dump_config_yaml(config, include_secrets=True)
    tmp = dst.with_name(f".{dst.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    if os.name == "posix" and config.llm.api_key_inline:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, dst)


def load_config(path: str | Path) -> FleetConfig:
    config_path = Path(path).expanduser()
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    migrated, _ = migrate_raw_config(raw)
    return FleetConfig.model_validate(migrated)
