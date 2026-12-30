"""Defense-in-depth redaction for anything written to logs, receipts or the API."""

from __future__ import annotations

import re

SECRET_PATTERN = re.compile(r"(fm2_[A-Za-z0-9._~+/=-]+|Bearer\s+[A-Za-z0-9._~+/=-]+)")


def redact(text: str) -> str:
    """Remove Sprites bearer tokens from free-form text."""
    return SECRET_PATTERN.sub("[redacted]", text)


def sanitize(value: object, limit: int = 600) -> str:
    """Collapse whitespace, redact secrets and bound the length of stored text."""
    cleaned = " ".join(redact(str(value)).split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned
