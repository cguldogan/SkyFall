"""Interactive async human-in-the-loop approval broker."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

from cua_fleet.events import EventBus
from cua_fleet.models import ApprovalRequest, ApprovalStatus, utc_now


class ApprovalBroker:
    def __init__(self, events: EventBus, timeout_secs: int = 300) -> None:
        self._events = events
        self._timeout_secs = timeout_secs
        self._requests: dict[str, ApprovalRequest] = {}
        self._futures: dict[str, asyncio.Future[ApprovalStatus]] = {}
        # Session grants: (session_key, machine_id, tool)
        self._session_grants: set[tuple[str, str, str]] = set()

    def list_requests(self, pending_only: bool = False) -> list[ApprovalRequest]:
        items = list(self._requests.values())
        if pending_only:
            items = [r for r in items if r.status == ApprovalStatus.PENDING]
        return list(reversed(items[-100:]))

    def get(self, approval_id: str) -> ApprovalRequest | None:
        return self._requests.get(approval_id)

    async def request_approval(
        self,
        *,
        task_id: str | None,
        session_key: str,
        caller: str,
        machine_id: str,
        tool: str,
        arguments: dict[str, Any],
        reason: str,
        risk_level: Literal["low", "medium", "high"],
    ) -> ApprovalStatus:
        # High-risk actions NEVER reuse a session grant
        grant_key = (session_key, machine_id, tool)
        if risk_level != "high" and grant_key in self._session_grants:
            return ApprovalStatus.APPROVED_SESSION

        req_id = f"apr_{uuid.uuid4().hex[:10]}"
        req = ApprovalRequest(
            id=req_id,
            task_id=task_id,
            caller=caller,
            machine_id=machine_id,
            tool=tool,
            arguments=arguments,
            reason=reason,
            risk_level=risk_level,
        )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ApprovalStatus] = loop.create_future()
        self._requests[req_id] = req
        self._futures[req_id] = fut

        await self._events.publish("approval_required", req.model_dump(mode="json"))

        try:
            status = await asyncio.wait_for(fut, timeout=self._timeout_secs)
            if status == ApprovalStatus.APPROVED_SESSION and risk_level != "high":
                self._session_grants.add(grant_key)
            return status
        except TimeoutError:
            req.status = ApprovalStatus.TIMEOUT
            req.resolved_at = utc_now()
            await self._events.publish("approval_resolved", req.model_dump(mode="json"))
            return ApprovalStatus.TIMEOUT
        except asyncio.CancelledError:
            if req.status == ApprovalStatus.PENDING:
                req.status = ApprovalStatus.CANCELLED
                req.resolved_at = utc_now()
                await self._events.publish("approval_resolved", req.model_dump(mode="json"))
            raise
        finally:
            self._futures.pop(req_id, None)

    async def resolve(
        self,
        approval_id: str,
        decision: Literal["approve", "approve_session", "deny"],
        resolved_by: str = "operator",
    ) -> ApprovalRequest:
        req = self._requests.get(approval_id)
        if req is None:
            raise KeyError(f"Unknown approval request '{approval_id}'")
        if req.status != ApprovalStatus.PENDING:
            return req

        status_map = {
            "approve": ApprovalStatus.APPROVED,
            "approve_session": (
                ApprovalStatus.APPROVED if req.risk_level == "high" else ApprovalStatus.APPROVED_SESSION
            ),
            "deny": ApprovalStatus.DENIED,
        }
        new_status = status_map[decision]
        req.status = new_status
        req.resolved_at = utc_now()
        req.resolved_by = resolved_by

        fut = self._futures.get(approval_id)
        if fut and not fut.done():
            fut.set_result(new_status)

        await self._events.publish("approval_resolved", req.model_dump(mode="json"))
        return req

    async def cancel_all(self) -> int:
        cancelled = 0
        self._session_grants.clear()
        for req_id, fut in list(self._futures.items()):
            req = self._requests.get(req_id)
            if req and req.status == ApprovalStatus.PENDING:
                req.status = ApprovalStatus.CANCELLED
                req.resolved_at = utc_now()
                req.resolved_by = "emergency_stop"
                await self._events.publish("approval_resolved", req.model_dump(mode="json"))
            if not fut.done():
                fut.set_result(ApprovalStatus.CANCELLED)
                cancelled += 1
        return cancelled
