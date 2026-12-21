"""Interactive async agent-to-operator question broker (Web UI popup modal)."""

from __future__ import annotations

import asyncio
import uuid

from cua_fleet.events import EventBus
from cua_fleet.models import QuestionStatus, UserQuestion, utc_now


class QuestionBroker:
    def __init__(self, events: EventBus, timeout_secs: int = 300) -> None:
        self._events = events
        self._timeout_secs = timeout_secs
        self._questions: dict[str, UserQuestion] = {}
        self._futures: dict[str, asyncio.Future[tuple[QuestionStatus, str | None]]] = {}

    def list_questions(self, pending_only: bool = False) -> list[UserQuestion]:
        items = list(self._questions.values())
        if pending_only:
            items = [q for q in items if q.status == QuestionStatus.PENDING]
        return list(reversed(items[-50:]))

    def get(self, question_id: str) -> UserQuestion | None:
        return self._questions.get(question_id)

    async def ask(
        self,
        *,
        task_id: str | None,
        caller: str,
        machine_id: str | None,
        question: str,
        context: str = "",
        options: list[str] | None = None,
    ) -> tuple[QuestionStatus, str | None]:
        qid = f"qst_{uuid.uuid4().hex[:10]}"
        item = UserQuestion(
            id=qid,
            task_id=task_id,
            caller=caller,
            machine_id=machine_id,
            question=question,
            context=context,
            options=list(options or []),
        )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[QuestionStatus, str | None]] = loop.create_future()
        self._questions[qid] = item
        self._futures[qid] = fut

        await self._events.publish("question_asked", item.model_dump(mode="json"))

        try:
            return await asyncio.wait_for(fut, timeout=self._timeout_secs)
        except TimeoutError:
            item.status = QuestionStatus.TIMEOUT
            item.resolved_at = utc_now()
            await self._events.publish("question_resolved", item.model_dump(mode="json"))
            return QuestionStatus.TIMEOUT, None
        except asyncio.CancelledError:
            if item.status == QuestionStatus.PENDING:
                item.status = QuestionStatus.CANCELLED
                item.resolved_at = utc_now()
                await self._events.publish("question_resolved", item.model_dump(mode="json"))
            raise
        finally:
            self._futures.pop(qid, None)

    async def respond(
        self,
        question_id: str,
        *,
        answer: str | None = None,
        cancel: bool = False,
    ) -> UserQuestion:
        item = self._questions.get(question_id)
        if item is None:
            raise KeyError(f"Unknown question '{question_id}'")
        if item.status != QuestionStatus.PENDING:
            return item

        if cancel:
            item.status = QuestionStatus.CANCELLED
            item.answer = None
        else:
            item.status = QuestionStatus.ANSWERED
            item.answer = (answer or "").strip()
        item.resolved_at = utc_now()

        fut = self._futures.get(question_id)
        if fut and not fut.done():
            fut.set_result((item.status, item.answer))

        await self._events.publish("question_resolved", item.model_dump(mode="json"))
        return item

    async def cancel_all(self) -> int:
        cancelled = 0
        for qid, fut in list(self._futures.items()):
            item = self._questions.get(qid)
            if item and item.status == QuestionStatus.PENDING:
                item.status = QuestionStatus.CANCELLED
                item.resolved_at = utc_now()
                await self._events.publish("question_resolved", item.model_dump(mode="json"))
            if not fut.done():
                fut.set_result((QuestionStatus.CANCELLED, None))
                cancelled += 1
        return cancelled
