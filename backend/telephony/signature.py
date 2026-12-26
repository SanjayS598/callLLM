from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterable


def sign(token: str, url: str, params: Iterable[tuple[str, str]] = ()) -> str:
    payload = url + "".join(k + v for k, v in sorted(set(params)))
    return base64.b64encode(hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()).decode()


def valid(token: str, urls: Iterable[str], params: Iterable[tuple[str, str]], signature: str | None) -> bool:
    params = list(params)
    given = (signature or "").encode()
    return any([hmac.compare_digest(sign(token, url, params).encode(), given) for url in urls])
