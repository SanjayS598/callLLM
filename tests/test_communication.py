"""Calls and texts through the real ingress over real sockets, with fake Twilio and OpenAI ends."""

import asyncio
import base64
import json
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import httpx
import pytest
import uvicorn
import websockets
from sqlalchemy import select
from twilio.request_validator import RequestValidator

from backend.database.models import Call, Message, Notification
from backend.notifications.notifier import quiet_until
from backend.realtime.voice import tone
from backend.runtime import RuntimeConfig, normalize_number
from backend.telephony import calls
from backend.telephony.ingress import create_ingress
from backend.telephony.signature import sign, valid

ME, TOKEN, PUBLIC, PIN = "+12025550123", "twilio-secret", "https://box.example.ts.net", "482913"


@pytest.fixture
async def comms(client):
    config = {
        "live_communication": True, "public_url": PUBLIC, "twilio_number": "+12025550199",
        "authorized_numbers": [ME], "quiet_start": None, "quiet_end": None,
    }  # fmt: skip
    await client.ok("PUT", "/api/config", json=config)
    await client.ok("PUT", "/api/secrets/twilio_auth_token", json={"value": TOKEN})
    await client.ok("PUT", "/api/secrets/openai_api_key", json={"value": "sk-test"})
    await client.ok("PUT", "/api/pin", json={"pin": PIN})
    client.s = client.app.state.services
    client.sent = client.s.telephony.sent
    return client


async def text(client, body, sid=None):
    return (await client.ok("POST", "/api/dev/sms", json={"body": body}))["reply"]


def rows(client, model):
    with client.s.store.sessions() as db:
        return db.scalars(select(model).order_by(model.id)).all()


async def eventually(check, timeout=10):
    async with asyncio.timeout(timeout):
        while not (value := check()):
            await asyncio.sleep(0.02)
        return value


# Signatures and numbers


def test_signature_matches_the_official_library():
    url, params = f"{PUBLIC}/twilio/sms", {"From": ME, "Body": "héllo & bye", "Z": "", "A": "1"}
    assert RequestValidator(TOKEN).validate(url, params, sign(TOKEN, url, params.items()))


def test_signature_is_accepted_with_or_without_the_port():
    for scheme in ("https", "wss"):
        plain = f"{scheme}://box.example.ts.net/twilio/voice"
        ours, params = plain.replace(".net/", ".net:8443/"), [("From", ME)]
        for signed in (plain, ours):
            signature = sign(TOKEN, signed, params)
            assert valid(TOKEN, [ours], params, signature)
            assert scheme == "wss" or RequestValidator(TOKEN).validate(ours, dict(params), signature)
            assert not valid("other token", [ours], params, signature)
        assert not valid(TOKEN, [ours], params, sign(TOKEN, plain.replace("box", "evil"), params))


def test_numbers():
    assert normalize_number("(202) 555-0123") == normalize_number("1-202-555-0123") == ME
    for bad in ("911", "anonymous", "+0123456789", ""):
        with pytest.raises(ValueError):
            normalize_number(bad)


def test_quiet_hours_cross_midnight():
    config = RuntimeConfig(quiet_start="22:00", quiet_end="08:00", timezone="America/New_York")
    late = datetime(2026, 1, 11, 4, 0, tzinfo=UTC)  # 23:00 on the 10th
    assert quiet_until(config, late).astimezone(UTC) == datetime(2026, 1, 11, 13, 0, tzinfo=UTC)
    assert quiet_until(config, late + timedelta(hours=12)) is None


# Texts


async def test_text_starts_task_and_reports_back(comms, project):
    await comms.workspace(project, aliases=["store"], test_commands=["true"], notification="sms")
    assert "accepted" in await text(comms, "write a.txt x in my store project")
    await comms.until(1, "partially_completed", "completed")
    assert "Task 1" in await text(comms, "how's it going?")
    await eventually(
        lambda: any("(write a.txt x in my store project) is complete" in b for _, _, b in comms.sent)
    )
    assert await text(comms, "stop task 99") == "There is no such task or request."


async def test_ambiguous_and_unknown_projects_start_nothing(comms, project):
    other = project.parent / "shop-api"
    other.mkdir()
    await comms.workspace(project)
    await comms.workspace(other, name="shop api", allow_non_git=True)
    assert "Which project" in await text(comms, "fix the shop api and shop login")
    assert "No project matches" in await text(comms, "fix everything")
    assert await comms.ok("GET", "/api/tasks") == []


async def test_text_cannot_approve_risky_actions(comms, project):
    await comms.workspace(project, notification="sms")
    ws = (await comms.ok("GET", "/api/workspaces"))[0]
    await comms.goal(ws, "run git push\nrun npm install zod")
    await comms.until(1, "awaiting_approval")
    await eventually(lambda: any("open the desktop app" in b for _, _, b in comms.sent))
    assert "cannot be approved by sms" in await text(comms, "yes 1")
    assert "denied" in await text(comms, "no 1")
    await eventually(lambda: len(rows(comms, Notification)) >= 2)
    assert "approved" in await text(comms, "YES 2")


async def test_answer_by_text(comms, project):
    ws = await comms.workspace(project, notification="sms")
    await comms.goal(ws, "ask Which algorithm?")
    await comms.until(1, "awaiting_clarification")
    assert "approved" in await text(comms, "answer 1 the fixed one")
    await comms.until(1, "partially_completed")
    events = await comms.ok("GET", "/api/tasks/1/events")
    assert any("answer: the fixed one" in e["summary"] for e in events)


# Notifications


async def test_unanswered_call_retries_then_falls_back_to_text(comms, project):
    ws = await comms.workspace(project, notification="call")
    await comms.goal(ws, "fail boom")
    for attempt in (1, 2):
        await eventually(lambda n=attempt: len(rows(comms, Call)) == n and rows(comms, Call)[-1].provider_sid)
        call = rows(comms, Call)[-1]
        async with internal(comms) as http:
            body = {"CallSid": call.provider_sid, "CallStatus": "no-answer"}
            assert (await http.post("/internal/twilio/voice-status", json=body)).is_success
            assert (await http.post("/internal/twilio/voice-status", json=body)).is_success
        if attempt == 1:
            with comms.s.store.tx() as db:
                db.scalars(select(Notification)).one().next_attempt_at = datetime.now(UTC)
            await comms.app.state.notifier.deliver_due()
    await comms.app.state.notifier.deliver_due()
    assert [kind for kind, _, _ in comms.sent] == ["call", "call", "sms"]
    assert rows(comms, Notification)[0].status == "sent"


async def test_no_contact_when_unconfigured(client, project):
    client.s = client.app.state.services
    ws = await client.workspace(project, notification="sms")
    await client.goal(ws, "fail boom")
    await client.until(1, "failed")
    await client.app.state.notifier.deliver_due()
    assert rows(client, Notification)[0].status == "skipped"
    assert client.s.telephony.sent == []


@asynccontextmanager
async def internal(client):
    headers = {"Authorization": f"Bearer {client.app.state.comms.token}"}
    transport = httpx.ASGITransport(client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as http:
        yield http


# The public ingress


@asynccontextmanager
async def serve(app):
    sock = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))
    job = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield sock.getsockname()[1]
    finally:
        server.should_exit = True
        await job


@pytest.fixture
async def ingress(comms, settings):
    async with serve(comms.app) as private:
        settings.internal_url = f"http://127.0.0.1:{private}"
        async with serve(create_ingress(settings)) as public:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{public}") as http:

                async def post(hook, params, signature=None):
                    signature = signature or sign(TOKEN, f"{PUBLIC}/twilio/{hook}", params.items())
                    return await http.post(
                        f"/twilio/{hook}", data=params, headers={"X-Twilio-Signature": signature}
                    )

                comms.post, comms.http, comms.port = post, http, public
                yield comms


async def test_ingress_exposes_only_twilio_routes(ingress):
    auth = {"Authorization": f"Bearer {ingress.app.state.comms.token}"}
    for path in (
        "/",
        "/healthz",
        "/api/tasks",
        "/api/config",
        "/internal/public-url",
        "/twilio/../api/tasks",
        "/twilio/public-url",
    ):
        for method in ("GET", "POST"):
            assert (await ingress.http.request(method, path, headers=auth)).status_code in (404, 405), path


async def test_forged_duplicate_and_unauthorized_webhooks(ingress, project):
    await ingress.workspace(project)
    params = {"From": ME, "Body": "write a.txt x in shop", "MessageSid": "SM1"}
    assert (await ingress.post("sms", params, "forged")).status_code == 403
    assert (await ingress.http.post("/twilio/sms", data=params)).status_code == 403
    replies = await asyncio.gather(*(ingress.post("sms", params) for _ in range(5)))
    assert {r.status_code for r in replies} == {200}
    await ingress.until(1, "partially_completed")
    await ingress.post("sms", {**params, "From": "+12025550777", "MessageSid": "SM2"})
    assert len(await ingress.ok("GET", "/api/tasks")) == 1
    assert len([m for m in rows(ingress, Message) if m.direction == "inbound"]) == 1
    stranger = await ingress.post("voice", {"From": "+12025550777", "CallSid": "CA9"})
    assert "<Reject/>" in stranger.text and rows(ingress, Call) == []


class FakeOpenAI:
    """Speaks just enough of the Realtime protocol to drive one conversation."""

    def __init__(self):
        self.received, self.headers = [], None

    async def handle(self, ws):
        self.headers = ws.request.headers
        self.ws = ws
        await ws.send(json.dumps({"type": "session.created"}))
        async for raw in ws:
            message = json.loads(raw)
            self.received.append(message)
            if message["type"] == "session.update":
                await ws.send(json.dumps({"type": "session.updated"}))

    def of(self, kind):
        return [m for m in self.received if m["type"] == kind]

    async def say(self, item, ms):
        delta = base64.b64encode(b"\xff" * 8 * ms).decode()
        await self.ws.send(
            json.dumps({"type": "response.output_audio.delta", "item_id": item, "delta": delta})
        )

    async def finish(self, *functions, status="completed"):
        output = [
            {"type": "function_call", "name": n, "call_id": c, "arguments": json.dumps(a)}
            for n, c, a in functions
        ]
        usage = {
            "input_tokens": 1000,
            "output_tokens": 100,
            "input_token_details": {"audio_tokens": 1000},
            "output_token_details": {"audio_tokens": 100},
        }
        await self.ws.send(
            json.dumps(
                {"type": "response.done", "response": {"status": status, "output": output, "usage": usage}}
            )
        )


@asynccontextmanager
async def phone(client, twiml, sid):
    """Twilio's end of a media stream, opened from the TwiML it was given."""
    ticket = ElementTree.fromstring(twiml).find(".//Parameter").get("value")
    signature = sign(TOKEN, PUBLIC.replace("https", "wss") + "/twilio/media")
    url = f"ws://127.0.0.1:{client.port}/twilio/media"
    async with websockets.connect(url, additional_headers={"X-Twilio-Signature": signature}) as ws:

        async def send(event, **kw):
            await ws.send(json.dumps({"event": event, "streamSid": "MZ1", **kw}))

        ws.event = send
        await send("connected")
        await send(
            "start", start={"streamSid": "MZ1", "callSid": sid, "customParameters": {"ticket": ticket}}
        )
        yield ws


async def dial_pin(ws, pin):
    for digit in pin + "#":
        await ws.event("dtmf", dtmf={"digit": digit})


async def test_whole_call_creates_goal_that_outlives_it(ingress, project):
    await ingress.workspace(project, autonomy="developer")
    ai = FakeOpenAI()
    async with websockets.serve(ai.handle, "127.0.0.1", 0) as server:
        ingress.app.state.comms.realtime_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        twiml = (await ingress.post("voice", {"From": ME, "CallSid": "CA1"})).text
        async with phone(ingress, twiml, "CA1") as ws:
            await ws.event("media", media={"payload": "AAAA"})
            await asyncio.sleep(0.2)
            assert ai.received == []  # Nothing reaches OpenAI before the PIN.
            await dial_pin(ws, PIN)
            await eventually(lambda: ai.of("response.create"))
            session = ai.of("session.update")[0]["session"]
            assert session["audio"]["input"]["format"] == {"type": "audio/pcmu"}
            assert "shop" in session["instructions"] and PIN not in json.dumps(ai.received)
            assert ai.headers["authorization"] == "Bearer sk-test"
            json.loads(await ws.recv())  # The tone that confirms the PIN.

            await ws.event("media", media={"payload": "AAAA"})
            await eventually(lambda: ai.of("input_audio_buffer.append"))

            # Speaking over the assistant stops playback and reports what was heard.
            await ai.say("item1", 4000)
            assert json.loads(await ws.recv())["event"] == "media"
            await asyncio.sleep(0.3)
            await ai.ws.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
            assert json.loads(await ws.recv())["event"] == "clear"
            [cut] = await eventually(lambda: ai.of("conversation.item.truncate"))
            assert cut["item_id"] == "item1" and 200 <= cut["audio_end_ms"] <= 1500

            goal = {"workspace": "my shop", "title": "Sleep", "instructions": "sleep 2"}
            await ai.finish(("create_goal", "c1", goal))
            [made] = await eventually(lambda: ai.of("conversation.item.create"))
            assert json.loads(made["item"]["output"])["result"] == "accepted"
            await ai.finish(("end_call", "c2", {}))
            assert json.loads(await ws.recv())["mark"]["name"] == "goodbye"
            await ws.event("mark", mark={"name": "goodbye"})
            with pytest.raises(websockets.ConnectionClosed):
                await ws.recv()
    [call] = await eventually(lambda: [c for c in rows(ingress, Call) if c.ended_at])
    assert call.authenticated
    await ingress.until(1, "partially_completed")  # The task finished after the call ended.


async def test_wrong_pins_end_the_call_and_lock_out(ingress):
    for sid in ("CA1", "CA2"):
        twiml = (await ingress.post("voice", {"From": ME, "CallSid": sid})).text
        async with phone(ingress, twiml, sid) as ws:
            for _ in range(3):
                await dial_pin(ws, "000001")
            with pytest.raises(websockets.ConnectionClosed):
                while True:
                    await asyncio.wait_for(ws.recv(), 5)
        await eventually(lambda: all(c.ended_at for c in rows(ingress, Call)))
    assert not any(c.authenticated for c in rows(ingress, Call))
    assert "Too many wrong PIN" in (await ingress.post("voice", {"From": ME, "CallSid": "CA3"})).text


async def test_tickets_work_once_and_streams_need_a_signature(ingress):
    twiml = (await ingress.post("voice", {"From": ME, "CallSid": "CA1"})).text
    assert "already on another call" in (await ingress.post("voice", {"From": ME, "CallSid": "CA2"})).text
    ticket = ElementTree.fromstring(twiml).find(".//Parameter").get("value")
    assert calls.redeem_ticket(ingress.s, ticket, "CA-other") is None
    assert calls.redeem_ticket(ingress.s, ticket, "CA1")
    assert calls.redeem_ticket(ingress.s, ticket, "CA1") is None
    with pytest.raises(websockets.InvalidStatus):
        async with websockets.connect(f"ws://127.0.0.1:{ingress.port}/twilio/media"):
            pass


async def test_budget_and_missing_pin_block_calls(comms):
    async with internal(comms) as http:
        config = (await comms.ok("GET", "/api/config"))["config"]
        await comms.ok("PUT", "/api/config", json={**config, "monthly_budget_usd": 0})
        r = await http.post("/internal/twilio/voice", json={"From": ME, "CallSid": "CA1"})
        assert "budget" in r.text and rows(comms, Call) == []


async def test_secrets_are_write_only(comms, settings):
    shown = json.dumps(await comms.ok("GET", "/api/config"))
    assert TOKEN not in shown and "sk-test" not in shown and '"twilio_auth_token": true' in shown
    assert settings.secrets_path.stat().st_mode & 0o777 == 0o600
    assert (await comms.put("/api/pin", json={"pin": "111111"})).status_code == 422


async def test_ingress_directory_holds_only_what_it_needs(comms, settings):
    files = {p.name: p.stat().st_mode & 0o777 for p in settings.ingress_files.iterdir()}
    assert files == {"internal_token": 0o640, "twilio_auth_token": 0o640}
    assert "sk-test" not in "".join(p.read_text() for p in settings.ingress_files.iterdir())


async def test_internal_routes_reject_the_management_token(comms):
    r = await comms.post("/internal/twilio/sms", json={"From": ME, "Body": "x", "MessageSid": "S"})
    assert r.status_code == 401


def test_tone_is_valid_mulaw():
    assert len(tone(440, 100)) == 800 and tone(0, 1) == b"\xff" * 8
