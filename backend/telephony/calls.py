"""Starting calls, in either direction. The conversation itself is in realtime/voice.py."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select

from backend.database.models import Call, now
from backend.runtime import normalize_number
from backend.services import Services
from backend.telephony.providers import DeliveryError

TICKET_LIFE = timedelta(minutes=5)
_ACTIVE = ("dialing", "ringing", "in-progress")


def say(text: str) -> str:
    return f"<Response><Say>{escape(text)}</Say><Hangup/></Response>"


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def _stream(public_url: str, ticket: str, greeting: str) -> str:
    url = quoteattr(public_url.replace("https://", "wss://", 1) + "/twilio/media")
    return (
        f"<Response><Say>{escape(greeting)} Enter your PIN, then press pound.</Say>"
        f'<Connect><Stream url={url}><Parameter name="ticket" value="{ticket}"/></Stream></Connect></Response>'
    )


def line_busy(s: Services) -> bool:
    since = now() - timedelta(minutes=s.config.max_call_minutes + 5)
    with s.store.sessions() as db:
        query = select(Call.id).where(
            Call.status.in_(_ACTIVE), Call.ended_at.is_(None), Call.created_at > since
        )
        return db.scalars(query).first() is not None


def blocked(s: Services) -> str | None:
    if not s.pin.is_set:
        return "CallLLM has no PIN yet. Set one in the desktop app."
    if s.pin.locked:
        return "Too many wrong PIN attempts. Try again later, or reset the PIN in the desktop app."
    if s.over_budget():
        return "This month's CallLLM budget has been reached."
    if not s.secrets.get("openai_api_key"):
        return "CallLLM voice is not configured yet."
    return None


def incoming(s: Services, params: dict[str, str]) -> str:
    """Answer Twilio's voice webhook. A repeated webhook reuses the same call."""
    config = s.config
    try:
        number = normalize_number(params.get("From", ""))
    except ValueError:
        return "<Response><Reject/></Response>"
    sid = params.get("CallSid", "")
    if number not in config.authorized_numbers or not sid:
        with s.store.tx() as db:
            s.store.audit(db, "voice", "call.rejected", number=number)
        return "<Response><Reject/></Response>"
    if not config.live_communication:
        return say("CallLLM is turned off.")
    if problem := blocked(s):
        return say(problem)
    ticket = secrets.token_urlsafe(24)
    with s.store.sessions() as db:
        known = db.scalar(select(Call).where(Call.provider_sid == sid))
    if known:
        if known.status != "ringing" or known.ended_at:
            return say("Goodbye.")
    elif line_busy(s):
        return say("CallLLM is already on another call.")
    with s.store.tx() as db:
        call = db.get(Call, known.id) if known else Call(direction="inbound", number=number, provider_sid=sid)
        call.status, call.ticket_hash = "ringing", _digest(ticket)
        db.add(call)
    return _stream(config.public_url, ticket, "CallLLM.")


async def dial(s: Services, task_id: int | None, notification_id: int | None = None) -> int:
    config = s.config
    if problem := s.ready_to_send(config) or (None if s.telephony.simulated else blocked(s)):
        raise DeliveryError(problem, False)
    ticket, to = secrets.token_urlsafe(24), config.authorized_numbers[0]
    with s.store.tx() as db:
        call = Call(
            direction="outbound", number=to, status="dialing", ticket_hash=_digest(ticket), task_id=task_id,
            notification_id=notification_id, simulated=s.telephony.simulated,
        )  # fmt: skip
        db.add(call)
    twiml = _stream(
        config.public_url or "https://simulated.invalid", ticket, "This is CallLLM with an update."
    )
    try:
        sid = await s.telephony.call(
            config.twilio_number or "", to, twiml, f"{config.public_url}/twilio/voice-status"
        )
    except BaseException:
        s.finish_call(call.id, "failed")
        raise
    with s.store.tx() as db:
        db.get_one(Call, call.id).provider_sid = sid
    return call.id


def redeem_ticket(s: Services, ticket: str, call_sid: str) -> Call | None:
    """Tie a media stream to the call it was issued for. Each ticket works once."""
    if not ticket or not call_sid:
        return None
    with s.store.tx() as db:
        call = db.scalar(select(Call).where(Call.ticket_hash == _digest(ticket)))
        if not call or call.ended_at or call.created_at < now() - TICKET_LIFE:
            return None
        if call.provider_sid and call.provider_sid != call_sid:
            return None
        call.ticket_hash, call.status, call.provider_sid = None, "in-progress", call_sid
        return call
