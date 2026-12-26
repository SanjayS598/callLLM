from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

from backend.orchestration.store import Store

_MAX_FAILURES, _WINDOW_S = 6, 3600


class PinGuard:
    """Checks the phone PIN, and stops accepting guesses after repeated failures."""

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _hash(pin: str, salt: str) -> str:
        return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

    @property
    def is_set(self) -> bool:
        return bool(self.store.get_setting("pin", None))

    def set(self, pin: str) -> None:
        if not re.fullmatch(r"\d{6,12}", pin):
            raise ValueError("Use a PIN of 6 to 12 digits.")
        if len(set(pin)) == 1 or pin in "01234567890123" or pin in "98765432109876":
            raise ValueError("That PIN is too easy to guess.")
        salt = secrets.token_hex(16)
        self.store.set_setting("pin", {"salt": salt, "hash": self._hash(pin, salt)})
        self.store.set_setting("pin_failures", [])

    def _recent_failures(self) -> list[float]:
        return [t for t in self.store.get_setting("pin_failures", []) if t > time.time() - _WINDOW_S]

    @property
    def locked(self) -> bool:
        # Counted across all callers, because caller ID can be forged.
        return len(self._recent_failures()) >= _MAX_FAILURES

    def check(self, pin: str) -> bool:
        saved = self.store.get_setting("pin", None)
        if not saved or self.locked:
            return False
        if hmac.compare_digest(self._hash(pin, saved["salt"]), saved["hash"]):
            self.store.set_setting("pin_failures", [])
            return True
        self.store.set_setting("pin_failures", [*self._recent_failures(), time.time()])
        return False
