from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path


def write_private(path: Path, text: str, mode: int = 0o600) -> None:
    """Replace a file in one step, so readers never see it missing, partial, or too widely readable."""
    temp = path.with_name(path.name + ".tmp")
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        os.fchmod(f.fileno(), mode)
        f.write(text)
    temp.replace(path)


def load_or_create_token(path: Path, mode: int = 0o600) -> str:
    """Return the token in a file, creating it if needed. By default only this user can read it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        token = path.read_text().strip()
        if len(token) < 32:
            raise RuntimeError(
                f"{path} does not hold a valid token; delete it to generate a new one"
            ) from None
        return token
    token = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), mode)
        f.write(token)
    return token


def token_matches(expected: str, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(expected.encode(), given.encode())
