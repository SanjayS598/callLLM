from __future__ import annotations

import re

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]
_ASSIGNED = re.compile(
    r"(?i)([\w-]*(?:password|passwd|secret|api[_-]?key|auth[_-]?token|access[_-]?token)[\w-]*"
    r"[\"']?\s*[=:]\s*[\"']?)([^\s\"',;]{6,})"
)
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}")


def redact(text: str) -> str:
    """Best-effort removal of credentials from text that will be stored or shown."""
    for pattern in _PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _BEARER.sub(r"\1[redacted]", text)
    return _ASSIGNED.sub(r"\1[redacted]", text)


def redact_data(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(v) for v in value]
    return value
