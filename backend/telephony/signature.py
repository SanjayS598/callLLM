from __future__ import annotations

import base64
import hashlib
import hmac
import re
from collections.abc import Iterable


def sign(token: str, url: str, params: Iterable[tuple[str, str]] = ()) -> str:
    payload = url + "".join(k + v for k, v in sorted(set(params)))
    return base64.b64encode(hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()).decode()


def valid(token: str, urls: Iterable[str], params: Iterable[tuple[str, str]], signature: str | None) -> bool:
    params = list(params)
    # Twilio leaves a non-standard port out of the address it signs for calls, but not for status updates.
    urls = {form for url in urls for form in (url, re.sub(r"^(\w+://[^/:]+):\d+", r"\1", url))}
    given = (signature or "").encode()
    return any([hmac.compare_digest(sign(token, url, params).encode(), given) for url in urls])
