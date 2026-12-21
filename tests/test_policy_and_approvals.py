"""Tests for PolicyEngine (Tier 1 vs Tier 2 invariants, ACLs, risky shell) and ApprovalBroker."""

from __future__ import annotations

import asyncio

import pytest
from cua_fleet.config import CallerConfig, FleetConfig, MachineConfig, MachinePolicy
from cua_fleet.events import EventBus
from cua_fleet.models import ApprovalStatus, PolicyAction, QuestionStatus
from cua_fleet.policy import ApprovalBroker, PolicyEngine, QuestionBroker


def _sample_config() -> FleetConfig:
    return FleetConfig(
        callers=[
            CallerConfig(id="dev-agent", token="secret-dev", allowed_machines=["dev-linux"]),
            CallerConfig(id="admin-agent", token="secret-admin", allowed_machines=[]),
        ],
        machines=[
            MachineConfig(
                id="dev-linux",
                name="Dev Linux",
                os="linux",
                tier=1,
                transport="spacesd",
                host="100.64.0.10",
                policy=MachinePolicy(
                    allow_shell=True,
                    allow_files=True,
                    allow_foreground=True,
                    require_approval_for_shell=False,
                    require_approval_for_foreground=True,
                    denied_apps=["1password"],
                ),
            ),
            MachineConfig(
                id="sensitive-mac",
                name="Sensitive Mac",
                os="macos",
                tier=2,
                transport="ssh_driver",
                ssh_target="user@sensitive-mac",
                allowed_callers=["webui"],
                policy=MachinePolicy(
                    allow_shell=True,  # validator MUST force this to False for Tier 2!
                    allow_files=True,  # validator MUST force this to False for Tier 2!
                    allow_foreground=False,
                    require_approval_for_actions=True,
                    allowed_apps=["com.apple.Calculator"],
                ),
            ),
        ],
    )


def test_tier2_forces_shell_and_files_off() -> None:
    cfg = _sample_config()
    sens = cfg.get_machine("sensitive-mac")
    assert sens is not None
    assert sens.policy.allow_shell is False
    assert sens.policy.allow_files is False


def test_policy_enforces_tier2_and_caller_acl() -> None:
    cfg = _sample_config()
    engine = PolicyEngine(cfg)
    sens = cfg.get_machine("sensitive-mac")
    dev = cfg.get_machine("dev-linux")

    # Caller ACL blocks dev-agent from sensitive-mac
    dec = engine.evaluate(caller="dev-agent", machine=sens, tool="list_windows", arguments={"machine": "sensitive-mac"})
    assert dec.action == PolicyAction.DENY

    # Even webui cannot run shell or read files on Tier 2
    dec_sh = engine.evaluate(caller="webui", machine=sens, tool="run_shell", arguments={"machine": "sensitive-mac", "command": "ls"})
    assert dec_sh.action == PolicyAction.DENY
    dec_rf = engine.evaluate(caller="webui", machine=sens, tool="read_file", arguments={"machine": "sensitive-mac", "path": "/tmp/a"})
    assert dec_rf.action == PolicyAction.DENY

    # Tier 2 read-only observation is allowed for webui; mutating GUI requires approval
    dec_obs = engine.evaluate(caller="webui", machine=sens, tool="get_window_state", arguments={"machine": "sensitive-mac", "pid": 1, "window_id": "w1"})
    assert dec_obs.action == PolicyAction.ALLOW
    dec_click = engine.evaluate(caller="webui", machine=sens, tool="click", arguments={"machine": "sensitive-mac", "pid": 1, "window_id": "w1"})
    assert dec_click.action == PolicyAction.REQUIRE_APPROVAL

    # Tier 2 foreground is denied
    dec_fg = engine.evaluate(
        caller="webui",
        machine=sens,
        tool="click",
        arguments={"machine": "sensitive-mac", "pid": 1, "window_id": "w1", "delivery_mode": "foreground"},
    )
    assert dec_fg.action == PolicyAction.DENY

    # Tier 2 allowed_apps enforces launch_app
    dec_ok_app = engine.evaluate(caller="webui", machine=sens, tool="launch_app", arguments={"machine": "sensitive-mac", "app": "com.apple.Calculator"})
    assert dec_ok_app.action == PolicyAction.REQUIRE_APPROVAL
    dec_bad_app = engine.evaluate(caller="webui", machine=sens, tool="launch_app", arguments={"machine": "sensitive-mac", "app": "com.apple.Terminal"})
    assert dec_bad_app.action == PolicyAction.DENY

    # Tier 1 safe shell is allowed when require_approval_for_shell=False, but risky shell STILL requires high-risk approval
    dec_safe_sh = engine.evaluate(caller="dev-agent", machine=dev, tool="run_shell", arguments={"machine": "dev-linux", "command": "uname -a"})
    assert dec_safe_sh.action == PolicyAction.ALLOW
    dec_risky = engine.evaluate(caller="dev-agent", machine=dev, tool="run_shell", arguments={"machine": "dev-linux", "command": "rm -rf /tmp/foo"})
    assert dec_risky.action == PolicyAction.REQUIRE_APPROVAL
    assert dec_risky.risk_level == "high"

    # Denied paths block ~/.ssh even on Tier 1
    dec_ssh = engine.evaluate(caller="dev-agent", machine=dev, tool="read_file", arguments={"machine": "dev-linux", "path": "~/.ssh/id_ed25519"})
    assert dec_ssh.action == PolicyAction.DENY


@pytest.mark.asyncio
async def test_approval_broker_session_grant_and_high_risk_bypass() -> None:
    events = EventBus()
    broker = ApprovalBroker(events, timeout_secs=5)

    # Medium risk approved for session
    waiter = asyncio.create_task(
        broker.request_approval(
            task_id="tsk_1",
            session_key="tsk_1",
            caller="webui",
            machine_id="sensitive-mac",
            tool="click",
            arguments={"x": 10},
            reason="Sensitive click",
            risk_level="medium",
        )
    )
    await asyncio.sleep(0.02)
    pending = broker.list_requests(pending_only=True)
    assert len(pending) == 1
    await broker.resolve(pending[0].id, "approve_session")
    assert await waiter == ApprovalStatus.APPROVED_SESSION

    # Second medium-risk click in same session auto-approves immediately
    second = await broker.request_approval(
        task_id="tsk_1",
        session_key="tsk_1",
        caller="webui",
        machine_id="sensitive-mac",
        tool="click",
        arguments={"x": 20},
        reason="Sensitive click",
        risk_level="medium",
    )
    assert second == ApprovalStatus.APPROVED_SESSION

    # High-risk request NEVER uses session grant and can be denied
    high_waiter = asyncio.create_task(
        broker.request_approval(
            task_id="tsk_1",
            session_key="tsk_1",
            caller="webui",
            machine_id="dev-linux",
            tool="run_shell",
            arguments={"command": "sudo reboot"},
            reason="Risky shell",
            risk_level="high",
        )
    )
    await asyncio.sleep(0.02)
    pending_high = broker.list_requests(pending_only=True)
    assert len(pending_high) == 1
    await broker.resolve(pending_high[0].id, "deny")
    assert await high_waiter == ApprovalStatus.DENIED


@pytest.mark.asyncio
async def test_question_broker_roundtrip() -> None:
    events = EventBus()
    qb = QuestionBroker(events, timeout_secs=5)

    waiter = asyncio.create_task(
        qb.ask(
            task_id="tsk_q1",
            caller="webui",
            machine_id="dev-linux",
            question="Which agent should build the app?",
            options=["Claude Code", "Codex"],
        )
    )
    await asyncio.sleep(0.02)
    pending = qb.list_questions(pending_only=True)
    assert len(pending) == 1
    assert pending[0].options == ["Claude Code", "Codex"]
    await qb.respond(pending[0].id, answer="Claude Code")
    status, answer = await waiter
    assert status == QuestionStatus.ANSWERED
    assert answer == "Claude Code"
