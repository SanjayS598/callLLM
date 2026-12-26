"""What the communication channels share."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from backend.config import Settings
from backend.database.models import Call, Conversation, Message, UsageRecord, now
from backend.orchestration.engine import Engine
from backend.orchestration.store import Store
from backend.runtime import RuntimeConfig, Secrets, load_config
from backend.security.pin import PinGuard
from backend.security.redact import redact
from backend.telephony.providers import DeliveryError, TelephonyProvider

log = logging.getLogger(__name__)

# Rough US list prices in USD, used only for estimates and the budget limit.
SMS_SEGMENT = 0.0113
CALL_MINUTE = {"inbound": 0.0125, "outbound": 0.018}
NUMBER_MONTH = 1.15
REALTIME_PER_M = {
    "gpt-realtime-2.1-mini": {"text_in": 0.6, "text_cached": 0.06, "text_out": 2.4, "audio_in": 10, "audio_cached": 0.3, "audio_out": 20},
}  # fmt: skip
# An unlisted model is assumed to be expensive, so the budget errs on the safe side.
REALTIME_UNKNOWN = {
    "text_in": 5,
    "text_cached": 0.5,
    "text_out": 25,
    "audio_in": 40,
    "audio_cached": 1,
    "audio_out": 80,
}


def sms_segments(body: str) -> int:
    plain = all(ord(c) < 128 for c in body)
    single, multi = (160, 153) if plain else (70, 67)
    return 1 if len(body) <= single else -(-len(body) // multi)


@dataclass
class Services:
    settings: Settings
    store: Store
    engine: Engine
    secrets: Secrets
    pin: PinGuard
    telephony: TelephonyProvider
    active_calls: set[int] = field(default_factory=set)
    clones: dict[str, asyncio.Task] = field(default_factory=dict)

    @property
    def config(self) -> RuntimeConfig:
        return load_config(self.store)

    def ready_to_send(self, config: RuntimeConfig) -> str | None:
        """Explain what prevents outgoing calls and texts, or return None."""
        if not config.authorized_numbers:
            return "No authorized phone number is configured."
        if self.telephony.simulated:
            return None
        if not config.live_communication:
            return "Live communication is turned off."
        if not config.twilio_number or not config.public_url:
            return "The Twilio number or public address is not configured."
        return None

    def spent_this_month(self) -> float:
        zone = ZoneInfo(self.config.timezone)
        start = datetime.now(zone).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        with self.store.sessions() as db:
            query = select(func.sum(UsageRecord.estimated_usd)).where(UsageRecord.created_at >= start)
            return db.scalar(query) or 0.0

    def over_budget(self) -> bool:
        return self.spent_this_month() >= self.config.monthly_budget_usd

    def record_usage(self, kind: str, usd: float, **detail) -> None:
        with self.store.tx() as db:
            db.add(
                UsageRecord(kind=kind, estimated_usd=0 if self.telephony.simulated else usd, detail=detail)
            )

    async def send_sms(self, to: str, body: str, task_id: int | None = None) -> None:
        config = self.config
        if problem := self.ready_to_send(config):
            raise DeliveryError(problem, False)
        if to not in config.authorized_numbers:
            raise DeliveryError("That number is not authorized.", False)
        body = redact(body)[:1200]
        simulated = self.telephony.simulated
        with self.store.tx() as db:
            row = Message(
                direction="outbound",
                number=to,
                body=body,
                status="sending",
                task_id=task_id,
                simulated=simulated,
            )
            db.add(row)
        status, sid = "failed", None
        try:
            url = f"{config.public_url}/twilio/sms-status"
            sid = await self.telephony.send_sms(config.twilio_number or "", to, body, url)
            status = "sent"
        finally:
            with self.store.tx() as db:
                saved = db.get_one(Message, row.id)
                saved.status, saved.provider_sid = status, sid
        self.record_usage("sms", sms_segments(body) * SMS_SEGMENT, segments=sms_segments(body))

    def focus(self, number: str) -> int | None:
        with self.store.sessions() as db:
            row = db.get(Conversation, number)
            return row.task_id if row else None

    def set_focus(self, number: str, task_id: int) -> None:
        with self.store.tx() as db:
            db.merge(Conversation(number=number, task_id=task_id, updated_at=now()))

    def finish_call(self, call_id: int, status: str) -> Call | None:
        """Close a call once, whichever of the stream or the status callback reports first."""
        with self.store.tx() as db:
            call = db.get_one(Call, call_id)
            if call.ended_at:
                return None
            call.status, call.ended_at, call.ticket_hash = status, now(), None
        if status == "completed":
            minutes = max(1, -(-(call.ended_at - call.created_at).total_seconds() // 60))
            self.record_usage("call", minutes * CALL_MINUTE[call.direction], minutes=minutes, call_id=call_id)
        return call
