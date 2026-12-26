from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from backend.database.models import Call, Message, Notification, Task, now
from backend.runtime import RuntimeConfig
from backend.services import Services
from backend.telephony import calls
from backend.telephony.providers import DeliveryError

log = logging.getLogger(__name__)
MAX_SEND_ATTEMPTS = 5


def quiet_until(config: RuntimeConfig, at: datetime) -> datetime | None:
    """The end of quiet hours if `at` falls inside them. Handles ranges that cross midnight."""
    if not config.quiet_start or not config.quiet_end or config.quiet_start == config.quiet_end:
        return None
    local = at.astimezone(ZoneInfo(config.timezone))
    start, end = time.fromisoformat(config.quiet_start), time.fromisoformat(config.quiet_end)
    clock = local.time()
    inside = start <= clock < end if start < end else clock >= start or clock < end
    return _next(local, end) if inside else None


def _next(local: datetime, clock: time) -> datetime:
    day = local.date() + timedelta(days=0 if local.time() < clock else 1)
    return datetime.combine(day, clock, local.tzinfo)


class Notifier:
    """Delivers outbox rows. An attempt with an unknown outcome is never repeated."""

    def __init__(self, services: Services, interval: float = 5):
        self.s, self.interval = services, interval
        self._job: asyncio.Task | None = None

    async def start(self) -> None:
        with self.s.store.tx() as db:
            for row in db.scalars(select(Notification).where(Notification.status == "sending")):
                row.status, row.error = "unknown", "The server stopped during delivery."
            for row in db.scalars(select(Message).where(Message.status == "sending")):
                row.status = "unknown"
        self._job = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._job:
            self._job.cancel()
            await asyncio.gather(self._job, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.deliver_due()
            except Exception:
                log.exception("Notification delivery failed")
            await asyncio.sleep(self.interval)

    async def deliver_due(self) -> None:
        self._sweep_lost_calls()
        with self.s.store.sessions() as db:
            query = select(Notification).where(
                Notification.status == "pending", Notification.next_attempt_at <= now()
            )
            due = db.scalars(query.order_by(Notification.id)).all()
        digest = []
        for row in due:
            config = self.s.config
            if self._outdated(row):
                self._save(row.id, status="obsolete")
            elif problem := self.s.ready_to_send(config):
                self._save(row.id, status="skipped", error=problem)
            elif row.channel == "digest" and row.attempts == 0:
                local = datetime.now(ZoneInfo(config.timezone))
                self._save(
                    row.id, attempts=1, next_attempt_at=_next(local, time.fromisoformat(config.digest_time))
                )
            elif row.channel == "digest":
                digest.append(row)
            elif until := quiet_until(config, now()):
                self._save(row.id, next_attempt_at=until)
            elif row.channel == "call":
                await self._call(row)
            else:
                await self._text([row], row.body)
        if digest:
            await self._text(
                digest, "CallLLM daily digest\n" + "\n".join(r.body.removeprefix("CallLLM: ") for r in digest)
            )

    def _outdated(self, row: Notification) -> bool:
        """A question that was answered elsewhere no longer needs a call."""
        if not row.task_state.startswith("awaiting_"):
            return False
        with self.s.store.sessions() as db:
            return db.get_one(Task, row.task_id).state != row.task_state

    def _save(self, row_id: int, **values) -> None:
        with self.s.store.tx() as db:
            row = db.get_one(Notification, row_id)
            for k, v in values.items():
                setattr(row, k, v)

    async def _text(self, rows: list[Notification], body: str) -> None:
        for row in rows:
            self._save(row.id, status="sending", attempts=row.attempts + 1)
        number = self.s.config.authorized_numbers[0]
        try:
            await self.s.send_sms(number, body, rows[0].task_id)
        except DeliveryError as exc:
            for row in rows:
                self._failed(row, exc)
            return
        for row in rows:
            self._save(row.id, status="sent")
        self.s.set_focus(number, rows[-1].task_id)

    def _failed(self, row: Notification, exc: DeliveryError) -> None:
        attempts = row.attempts + 1
        if exc.retry and attempts < MAX_SEND_ATTEMPTS:
            self._save(
                row.id,
                status="pending",
                error=str(exc),
                next_attempt_at=now() + timedelta(seconds=30 * 2**attempts),
            )
        else:
            self._save(row.id, status="failed", error=str(exc))

    async def _call(self, row: Notification) -> None:
        if calls.line_busy(self.s):
            self._save(row.id, next_attempt_at=now() + timedelta(minutes=2))
            return
        self._save(row.id, status="sending", attempts=row.attempts + 1)
        try:
            await calls.dial(self.s, row.task_id, row.id)
        except DeliveryError as exc:
            self._unanswered(row.id, str(exc), retry=exc.retry)
        else:
            with self.s.store.tx() as db:
                saved = db.get_one(Notification, row.id)
                # A very fast status callback may already have settled this row.
                if saved.status == "sending":
                    saved.status = "calling"

    def call_ended(self, call: Call) -> None:
        if not call.notification_id:
            return
        if call.authenticated:
            self._save(call.notification_id, status="sent")
        else:
            self._unanswered(call.notification_id, f"The call was not answered ({call.status}).", retry=True)

    def _unanswered(self, row_id: int, why: str, retry: bool) -> None:
        with self.s.store.tx() as db:
            row = db.get_one(Notification, row_id)
            row.error = why
            if retry and row.attempts <= self.s.config.call_retries:
                row.status, row.next_attempt_at = "pending", now() + timedelta(minutes=5)
            elif row.preference == "both":
                row.status = "failed"  # The text is already on its way separately.
            else:
                row.channel, row.status, row.attempts, row.next_attempt_at = "sms", "pending", 0, now()

    def _sweep_lost_calls(self) -> None:
        """Settle calls whose final status never arrived."""
        cutoff = now() - timedelta(minutes=self.s.config.max_call_minutes + 5)
        with self.s.store.sessions() as db:
            lost = db.scalars(select(Call.id).where(Call.ended_at.is_(None), Call.created_at < cutoff)).all()
        for call_id in lost:
            if call_id not in self.s.active_calls and (call := self.s.finish_call(call_id, "lost")):
                self.call_ended(call)
