"""Routes for calls and texts: a management half for the desktop, an internal half for the ingress."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from backend.database.models import AuditEvent, Call, Message, Notification, UsageRecord, now
from backend.notifications.notifier import Notifier
from backend.realtime import voice
from backend.runtime import RuntimeConfig, SecretName, save_config
from backend.security.auth import token_matches
from backend.services import NUMBER_MONTH, Services
from backend.telephony import calls, sms

log = logging.getLogger(__name__)
EMPTY = "<Response/>"
_FINAL = {"completed", "busy", "failed", "no-answer", "canceled"}


class SecretIn(BaseModel):
    value: str | None = Field(None, max_length=500)


class PinIn(BaseModel):
    pin: str


class TextIn(BaseModel):
    body: str = Field(min_length=1, max_length=1000)


def _row(row, *skip: str) -> dict:
    return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in skip}


class Communication:
    def __init__(self, services: Services, notifier: Notifier, internal_token: str):
        self.s, self.notifier, self.token = services, notifier, internal_token
        self.realtime_url = voice.REALTIME_URL
        self._jobs: set[asyncio.Task] = set()
        self.management = self._management()
        self.internal = self._internal()

    async def start(self) -> None:
        # Texts that arrived but were never handled. Tool keys make a repeat harmless.
        with self.s.store.sessions() as db:
            waiting = db.scalars(select(Message.id).where(Message.status == "received")).all()
        for message_id in waiting:
            self.spawn(sms.process(self.s, message_id))
        self._purge()

    async def stop(self) -> None:
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)

    def spawn(self, work) -> asyncio.Task:
        job = asyncio.create_task(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return job

    def _purge(self) -> None:
        cutoff = now() - timedelta(days=self.s.config.transcript_days)
        with self.s.store.tx() as db:
            db.execute(update(Call).where(Call.created_at < cutoff).values(transcript=[]))
            db.execute(delete(Message).where(Message.created_at < cutoff))

    # Management

    def _management(self) -> APIRouter:
        s, api = self.s, APIRouter()

        def recent(model, limit: int, *skip: str) -> list[dict]:
            with s.store.sessions() as db:
                return [
                    _row(r, *skip) for r in db.scalars(select(model).order_by(model.id.desc()).limit(limit))
                ]

        limit = Query(100, ge=1, le=500)

        @api.get("/config")
        async def get_config():
            return {
                "config": s.config,
                "secrets": s.secrets.present(),
                "pin_set": s.pin.is_set,
                "simulated": s.telephony.simulated,
            }

        @api.put("/config")
        async def put_config(body: RuntimeConfig):
            save_config(s.store, body)
            with s.store.tx() as db:
                s.store.audit(db, "dashboard", "config.change")
            return body

        @api.put("/secrets/{name}")
        async def put_secret(name: SecretName, body: SecretIn):
            s.secrets.set(name, (body.value or "").strip() or None)
            with s.store.tx() as db:
                s.store.audit(db, "dashboard", "secret.change", which=name)
            return s.secrets.present()

        @api.put("/pin", status_code=204)
        async def put_pin(body: PinIn):
            try:
                s.pin.set(body.pin)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            with s.store.tx() as db:
                s.store.audit(db, "dashboard", "pin.change")

        @api.get("/calls")
        async def list_calls(limit: int = limit):
            return recent(Call, limit, "ticket_hash")

        @api.get("/messages")
        async def list_messages(limit: int = limit):
            return recent(Message, limit)

        @api.get("/notifications")
        async def list_notifications(limit: int = limit):
            return recent(Notification, limit)

        @api.get("/audit")
        async def list_audit(limit: int = limit):
            return recent(AuditEvent, limit)

        @api.get("/usage")
        async def usage():
            total = s.spent_this_month()
            since = now() - timedelta(days=30)
            with s.store.sessions() as db:
                query = select(UsageRecord.kind, func.sum(UsageRecord.estimated_usd)).where(
                    UsageRecord.created_at >= since
                )
                kinds = dict(db.execute(query.group_by(UsageRecord.kind)).all())
            return {
                "month_to_date_usd": total, "budget_usd": s.config.monthly_budget_usd, "last_30_days_by_kind": kinds,
                "phone_number_monthly_usd": NUMBER_MONTH, "note": "Estimates from list prices, not bills.",
            }  # fmt: skip

        @api.post("/test/sms", status_code=202)
        async def test_sms(body: TextIn):
            """Text the user's own number."""
            if problem := s.ready_to_send(s.config):
                raise HTTPException(409, problem)
            await s.send_sms(s.config.authorized_numbers[0], body.body)

        @api.post("/test/call", status_code=202)
        async def test_call(task_id: int | None = None):
            return {"call_id": await calls.dial(s, task_id)}

        @api.post("/dev/sms")
        async def simulate_sms(body: TextIn):
            """Development only: pretend the user texted CallLLM."""
            if not s.telephony.simulated:
                raise HTTPException(404)
            if not s.config.authorized_numbers:
                raise HTTPException(409, "Add an authorized phone number first.")
            params = {
                "From": s.config.authorized_numbers[0],
                "Body": body.body,
                "MessageSid": f"DEV{uuid.uuid4().hex}",
            }
            return {"reply": await sms.process(s, sms.receive(s, params))}

        return api

    # Internal

    def _internal(self) -> APIRouter:
        s = self.s

        async def authorize(authorization: str = Header("")) -> None:
            if not token_matches(self.token, authorization.removeprefix("Bearer ")):
                raise HTTPException(401)

        api = APIRouter(prefix="/internal")
        guarded = APIRouter(dependencies=[Depends(authorize)])

        @guarded.get("/public-url")
        async def public_url():
            return {"url": s.config.public_url}

        @guarded.post("/twilio/voice")
        async def incoming_call(params: dict[str, str]):
            return Response(calls.incoming(s, params), media_type="application/xml")

        @guarded.post("/twilio/voice-status")
        async def call_status(params: dict[str, str]):
            status, sid = params.get("CallStatus", ""), params.get("CallSid", "")
            if status in _FINAL and sid:
                with s.store.sessions() as db:
                    call_id = db.scalar(select(Call.id).where(Call.provider_sid == sid))
                # An open stream reports its own end, after saving the conversation.
                if call_id and call_id not in s.active_calls and (call := s.finish_call(call_id, status)):
                    self.notifier.call_ended(call)
            return Response(EMPTY, media_type="application/xml")

        @guarded.post("/twilio/sms")
        async def incoming_sms(params: dict[str, str]):
            if message_id := sms.receive(s, params):
                self.spawn(sms.process(s, message_id))
            return Response(EMPTY, media_type="application/xml")

        @guarded.post("/twilio/sms-status")
        async def sms_status(params: dict[str, str]):
            status = params.get("MessageStatus", "")
            if status in ("delivered", "undelivered", "failed"):
                with s.store.tx() as db:
                    sid = params.get("MessageSid", "")
                    db.execute(update(Message).where(Message.provider_sid == sid).values(status=status))
            return Response(EMPTY, media_type="application/xml")

        @api.websocket("/media")
        async def media(ws: WebSocket):
            if not token_matches(self.token, ws.headers.get("authorization", "").removeprefix("Bearer ")):
                await ws.close(4401)
                return
            await ws.accept()
            session = voice.VoiceSession(s, ws, self.realtime_url)
            try:
                await session.run()
            finally:
                if session.call:
                    s.active_calls.discard(session.call.id)
                    if call := s.finish_call(session.call.id, "completed"):
                        self.notifier.call_ended(call)
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):  # The caller hung up first.
                pass

        api.include_router(guarded)
        return api


def communication_routes(services: Services, notifier: Notifier, internal_token: str) -> Communication:
    return Communication(services, notifier, internal_token)
