from __future__ import annotations

import logging
import uuid
from abc import ABC, abstractmethod

import httpx

from backend.runtime import Secrets

log = logging.getLogger(__name__)


class DeliveryError(RuntimeError):
    """`retry` is true only when the provider certainly did not accept the request."""

    def __init__(self, message: str, retry: bool):
        super().__init__(message)
        self.retry = retry


class TelephonyProvider(ABC):
    simulated: bool

    @abstractmethod
    async def send_sms(self, sender: str, to: str, body: str, status_url: str) -> str: ...

    @abstractmethod
    async def call(self, sender: str, to: str, twiml: str, status_url: str) -> str: ...


class FakeTelephony(TelephonyProvider):
    """Development only. Records what would have been sent and contacts nobody."""

    simulated = True

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def send_sms(self, sender, to, body, status_url) -> str:
        self.sent.append(("sms", to, body))
        return f"FAKE{uuid.uuid4().hex}"

    async def call(self, sender, to, twiml, status_url) -> str:
        self.sent.append(("call", to, twiml))
        return f"FAKE{uuid.uuid4().hex}"


class TwilioTelephony(TelephonyProvider):
    simulated = False

    def __init__(self, secrets: Secrets, client: httpx.AsyncClient | None = None):
        self.secrets = secrets
        self.http = client or httpx.AsyncClient(base_url="https://api.twilio.com", timeout=20)

    async def _post(self, resource: str, data: dict) -> str:
        sid, token = self.secrets.get("twilio_account_sid"), self.secrets.get("twilio_auth_token")
        if not sid or not token:
            raise DeliveryError("Twilio credentials are not configured.", False)
        try:
            r = await self.http.post(
                f"/2010-04-01/Accounts/{sid}/{resource}.json", data=data, auth=(sid, token)
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise DeliveryError(f"Could not reach Twilio: {type(exc).__name__}", True) from exc
        except httpx.HTTPError as exc:
            raise DeliveryError("Twilio did not answer; it may or may not have acted.", False) from exc
        if r.is_success:
            return r.json()["sid"]
        try:
            detail = r.json().get("message", "")
        except ValueError:
            detail = ""
        raise DeliveryError(f"Twilio refused ({r.status_code}): {detail}", r.status_code == 429)

    async def send_sms(self, sender, to, body, status_url) -> str:
        return await self._post(
            "Messages", {"From": sender, "To": to, "Body": body, "StatusCallback": status_url}
        )

    async def call(self, sender, to, twiml, status_url) -> str:
        data = {"From": sender, "To": to, "Twiml": twiml, "StatusCallback": status_url, "StatusCallbackEvent": "completed", "Timeout": "25"}  # fmt: skip
        return await self._post("Calls", data)
