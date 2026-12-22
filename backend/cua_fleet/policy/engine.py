"""Defense-in-depth policy evaluation for every fleet tool call."""

from __future__ import annotations

import difflib
import os
import re
from pathlib import PurePosixPath
from typing import Any

from cua_fleet.config import FleetConfig, MachineConfig
from cua_fleet.models import PolicyAction, PolicyDecision

READ_ONLY_TOOLS = {
    "list_machines",
    "list_apps",
    "list_windows",
    "get_window_state",
    "browser_state",
    "discover_agents",
}

MUTATING_GUI_TOOLS = {
    "launch_app",
    "click",
    "type_text",
    "press_key",
    "scroll",
    "invoke_menu",
    "browser_prepare",
    "browser_act",
}

BROWSER_APP_HINTS = ("chrome", "chromium", "msedge", "edge", "brave")

SHELL_TOOLS = {"run_shell"}
FILE_TOOLS = {"read_file", "write_file"}


def _normalize_path(raw: str) -> str:
    expanded = os.path.expanduser(raw.strip())
    return str(PurePosixPath(expanded.replace("\\", "/")))


def _matches_denied_path(path: str, denied_patterns: list[str]) -> str | None:
    norm = _normalize_path(path).lower()
    raw_lower = path.strip().replace("\\", "/").lower()
    for pat in denied_patterns:
        p_norm = _normalize_path(pat).lower()
        p_raw = pat.strip().replace("\\", "/").lower()
        for candidate in (norm, raw_lower):
            for target in (p_norm, p_raw):
                if candidate == target or candidate.startswith(target.rstrip("/") + "/"):
                    return pat
                if target.startswith("~/") and (
                    candidate.endswith("/" + target[2:]) or ("/" + target[2:] + "/") in candidate
                ):
                    return pat
    return None


class PolicyEngine:
    def __init__(self, config: FleetConfig) -> None:
        self._config = config
        self._risky_shell_res = [
            re.compile(pat, re.IGNORECASE) for pat in config.defaults.risky_shell_patterns
        ]

    def evaluate(
        self,
        *,
        caller: str,
        machine: MachineConfig | None,
        tool: str,
        arguments: dict[str, Any],
    ) -> PolicyDecision:
        if tool in ("list_machines", "wait", "ask_user"):
            return PolicyDecision(action=PolicyAction.ALLOW, reason="Safe local control tool")

        if machine is None:
            raw_mid = str(arguments.get("machine") or "").strip()
            valid_ids = [m.id for m in self._config.machines]
            hint = ""
            if raw_mid and valid_ids:
                close = difflib.get_close_matches(raw_mid, valid_ids, n=1, cutoff=0.45)
                if close:
                    hint = f" Did you mean '{close[0]}'?"
                hint += f" Valid machine IDs: {', '.join(valid_ids)}."
            elif valid_ids:
                hint = f" Valid machine IDs: {', '.join(valid_ids)}."
            return PolicyDecision(
                action=PolicyAction.DENY,
                reason=(
                    f"Unknown or missing target machine '{raw_mid}'.{hint}"
                    if raw_mid
                    else f"Target machine is required and must exist in fleet.yaml.{hint}"
                ),
                risk_level="medium",
            )

        # 1. Caller ACL checks
        if machine.allowed_callers and caller not in machine.allowed_callers:
            return PolicyDecision(
                action=PolicyAction.DENY,
                reason=f"Caller '{caller}' is not permitted to access machine '{machine.id}'",
                risk_level="high",
            )
        caller_cfg = self._config.get_caller(caller)
        if caller_cfg and caller_cfg.allowed_machines and machine.id not in caller_cfg.allowed_machines:
            return PolicyDecision(
                action=PolicyAction.DENY,
                reason=f"Caller '{caller}' ACL restricts access to '{machine.id}'",
                risk_level="high",
            )

        pol = machine.policy

        # 2. Tier 2 & shell/file invariants
        if tool in SHELL_TOOLS:
            if machine.tier == 2 or not pol.allow_shell:
                return PolicyDecision(
                    action=PolicyAction.DENY,
                    reason=f"Shell execution is forbidden on machine '{machine.id}' (Tier {machine.tier})",
                    risk_level="high",
                )
            cmd = str(arguments.get("command") or "")
            for rx in self._risky_shell_res:
                if rx.search(cmd):
                    return PolicyDecision(
                        action=PolicyAction.REQUIRE_APPROVAL,
                        reason=f"Shell command matched high-risk pattern: {rx.pattern}",
                        risk_level="high",
                    )
            if pol.require_approval_for_shell:
                return PolicyDecision(
                    action=PolicyAction.REQUIRE_APPROVAL,
                    reason=f"Shell execution on '{machine.id}' requires operator approval",
                    risk_level="medium",
                )
            return PolicyDecision(action=PolicyAction.ALLOW, reason="Shell permitted by machine policy")

        if tool in FILE_TOOLS:
            if machine.tier == 2 or not pol.allow_files:
                return PolicyDecision(
                    action=PolicyAction.DENY,
                    reason=f"File access is forbidden on machine '{machine.id}' (Tier {machine.tier})",
                    risk_level="high",
                )
            target_path = str(arguments.get("path") or "")
            denied = _matches_denied_path(
                target_path, [*self._config.defaults.denied_paths, *pol.denied_paths]
            )
            if denied:
                return PolicyDecision(
                    action=PolicyAction.DENY,
                    reason=f"Path '{target_path}' is blocked by denied_paths rule '{denied}'",
                    risk_level="high",
                )
            if tool == "write_file" and pol.require_approval_for_shell:
                return PolicyDecision(
                    action=PolicyAction.REQUIRE_APPROVAL,
                    reason=f"Writing file '{target_path}' on '{machine.id}' requires approval",
                    risk_level="medium",
                )
            return PolicyDecision(action=PolicyAction.ALLOW, reason="File access permitted")

        # 3. App allow/deny checks
        app_ref = str(
            arguments.get("app")
            or arguments.get("name")
            or arguments.get("bundle_id")
            or arguments.get("path")
            or arguments.get("aumid")
            or ""
        ).strip()
        if app_ref:
            app_lower = app_ref.lower()
            for denied_app in pol.denied_apps:
                if denied_app.lower() in app_lower:
                    return PolicyDecision(
                        action=PolicyAction.DENY,
                        reason=f"Application '{app_ref}' is blocked on '{machine.id}'",
                        risk_level="high",
                    )
            if tool == "launch_app" and pol.allowed_apps:
                if not any(a.lower() == app_lower for a in pol.allowed_apps):
                    return PolicyDecision(
                        action=PolicyAction.DENY,
                        reason=f"Application '{app_ref}' is not in allowed_apps for '{machine.id}'",
                        risk_level="high",
                    )

        if tool == "browser_prepare" and pol.allowed_apps:
            if not any(
                any(h in a.lower() for h in BROWSER_APP_HINTS)
                for a in pol.allowed_apps
            ):
                return PolicyDecision(
                    action=PolicyAction.DENY,
                    reason=f"Browser automation is not permitted by allowed_apps on '{machine.id}'",
                    risk_level="high",
                )

        # 4. Foreground input check
        delivery_mode = str(arguments.get("delivery_mode") or "background").lower()
        if delivery_mode == "foreground":
            if not pol.allow_foreground:
                return PolicyDecision(
                    action=PolicyAction.DENY,
                    reason=f"Foreground input is disabled on '{machine.id}' (Tier {machine.tier})",
                    risk_level="high",
                )
            if pol.require_approval_for_foreground:
                return PolicyDecision(
                    action=PolicyAction.REQUIRE_APPROVAL,
                    reason=f"Foreground input on '{machine.id}' requires operator approval",
                    risk_level="medium",
                )

        # 5. Read-only observations
        if tool in READ_ONLY_TOOLS:
            return PolicyDecision(action=PolicyAction.ALLOW, reason="Read-only observation permitted")

        # 6. Mutating GUI actions (especially Tier 2 sensitive machines)
        if tool in MUTATING_GUI_TOOLS and pol.require_approval_for_actions:
            return PolicyDecision(
                action=PolicyAction.REQUIRE_APPROVAL,
                reason=f"GUI action '{tool}' on Tier {machine.tier} machine '{machine.id}' requires approval",
                risk_level="medium",
            )

        return PolicyDecision(action=PolicyAction.ALLOW, reason="Permitted by machine policy")
