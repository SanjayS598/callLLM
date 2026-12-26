"""The only process exposed to the internet.

It accepts five Twilio routes, checks the request signature, and relays to the private server. It
reads two files, and has no database, no OpenAI key, and no management routes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl

import httpx
import websockets
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect

from backend.config import Settings
from backend.telephony.signature import valid

log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
WEBHOOKS = {"voice": "voice", "voice-status": "voice-status", "sms": "sms", "sms-status": "sms-status"}


def create_ingress(settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or Settings()
    files = settings.ingress_files

    def read(name: str) -> str:
        # Read each time, so a changed credential or a server started later is picked up.
        try:
            return (files / name).read_text().strip()
        except OSError:
            return ""

    def internal_auth() -> dict[str, str]:
        return {"Authorization": f"Bearer {read('internal_token')}"}

    http = client or httpx.AsyncClient(base_url=settings.internal_url, timeout=12)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await http.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def public_url() -> str:
        r = await http.get("/internal/public-url", headers=internal_auth())
        r.raise_for_status()
        return r.json()["url"]

    @app.post("/twilio/{hook}")
    async def webhook(hook: str, request: Request) -> Response:
        if hook not in WEBHOOKS:
            return Response(status_code=404)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return Response(status_code=413)
        token = read("twilio_auth_token")
        try:
            params = parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=200)
        except ValueError:
            return Response(status_code=400)
        try:
            base = await public_url()
            if not token or not base or not valid(
                token, [f"{base}/twilio/{hook}"], params, request.headers.get("x-twilio-signature")
            ):  # fmt: skip
                return Response(status_code=403)
            r = await http.post(
                f"/internal/twilio/{WEBHOOKS[hook]}", json=dict(params), headers=internal_auth()
            )
            r.raise_for_status()
        except httpx.HTTPError:
            log.exception("The private server did not handle %s", hook)
            return Response(status_code=502)
        return Response(r.text, media_type="application/xml")

    @app.websocket("/twilio/media")
    async def media(ws: WebSocket) -> None:
        token = read("twilio_auth_token")
        try:
            base = (await public_url()).replace("https://", "wss://", 1)
        except httpx.HTTPError:
            await ws.close(1011)
            return
        urls = [f"{base}/twilio/media", f"{base}/twilio/media/"]
        if not token or not valid(token, urls, [], ws.headers.get("x-twilio-signature")):
            await ws.close(4403)
            return
        await ws.accept()
        target = settings.internal_url.replace("http", "ws", 1) + "/internal/media"
        try:
            async with websockets.connect(
                target, additional_headers=internal_auth(), max_size=2**20
            ) as private:
                await _relay(ws, private)
        except (OSError, websockets.WebSocketException):
            log.exception("Media relay failed")
        finally:
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):  # The caller hung up first.
                pass

    return app


async def _relay(public: WebSocket, private) -> None:
    async def inward() -> None:
        try:
            while True:
                text = await public.receive_text()
                if len(text) > MAX_BODY:
                    return
                json.loads(text)
                await private.send(text)
        except (WebSocketDisconnect, ValueError, KeyError):
            return

    async def outward() -> None:
        async for text in private:
            await public.send_text(text)

    jobs = [asyncio.create_task(inward()), asyncio.create_task(outward())]
    _, rest = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    for job in rest:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)
