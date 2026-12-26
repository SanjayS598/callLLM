"""Settings the user changes while running, and the secrets kept beside them."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from backend.orchestration.store import Store
from backend.security.auth import write_private


def normalize_number(raw: str) -> str:
    """Return E.164. Ten digits are assumed to be a US number."""
    digits = re.sub(r"[\s().-]", "", raw)
    if re.fullmatch(r"\d{10}", digits):
        digits = "+1" + digits
    elif re.fullmatch(r"1\d{10}", digits):
        digits = "+" + digits
    if not re.fullmatch(r"\+[1-9]\d{7,14}", digits):
        raise ValueError("Enter a phone number with its country code, such as +12025550123.")
    return digits


def _zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        raise ValueError("Unknown time zone.") from None
    return value


def _public_url(value: str) -> str:
    if value and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", value.rstrip("/")):
        raise ValueError("Use an address like https://host.example.ts.net, without a path.")
    return value.rstrip("/")


PhoneNumber = Annotated[str, AfterValidator(normalize_number)]
Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Nothing is dialed, texted, or billed until the user turns this on.
    live_communication: bool = False
    public_url: Annotated[str, AfterValidator(_public_url)] = ""
    twilio_number: PhoneNumber | None = None
    authorized_numbers: list[PhoneNumber] = []
    realtime_model: str = Field("gpt-realtime-2.1-mini", pattern=r"^[\w.-]+$")
    voice: str = Field("marin", pattern=r"^[\w-]+$")
    sms_model: str | None = Field(None, pattern=r"^[\w.-]+$")
    timezone: Annotated[str, AfterValidator(_zone)] = "America/New_York"
    quiet_start: Clock | None = "22:00"
    quiet_end: Clock | None = "08:00"
    digest_time: Clock = "18:00"
    call_retries: int = Field(1, ge=0, le=5)
    max_call_minutes: int = Field(10, ge=1, le=55)
    monthly_budget_usd: float = Field(20, ge=0)
    store_transcripts: bool = True
    transcript_days: int = Field(30, ge=1, le=3650)


SecretName = Literal["twilio_account_sid", "twilio_auth_token", "openai_api_key"]


class Secrets:
    """A file readable only by this user. Values are written through the API but never returned."""

    def __init__(self, path: Path, ingress_dir: Path):
        self.path, self.ingress_dir = path, ingress_dir

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def get(self, name: SecretName) -> str | None:
        return self._read().get(name)

    def present(self) -> dict[str, bool]:
        data = self._read()
        return {n: bool(data.get(n)) for n in SecretName.__args__}

    def set(self, name: SecretName, value: str | None) -> None:
        data = self._read()
        if value:
            data[name] = value
        else:
            data.pop(name, None)
        write_private(self.path, json.dumps(data))
        if name == "twilio_auth_token":
            # The ingress needs this one to check signatures. Its directory limits who can read it.
            write_private(self.ingress_dir / name, value or "", 0o640)


def load_config(store: Store) -> RuntimeConfig:
    return RuntimeConfig.model_validate(store.get_setting("runtime", {}))


def save_config(store: Store, config: RuntimeConfig) -> None:
    store.set_setting("runtime", config.model_dump())
