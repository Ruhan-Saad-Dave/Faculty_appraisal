"""
Deterministic PII & Secret Scrubber for PBAS Support Chatbot Persistence & Telemetry.

Guarantees that sensitive personal identifiers, contact details, credentials, and API keys
are redacted BEFORE any chat message is written to PostgreSQL (`ai_copilot_sessions`) or
sent to audit monitoring (`activity_logs`).
"""
from __future__ import annotations

import re
from typing import Any, List, Tuple

_SCRUB_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "jwt_token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        "api_key",
        re.compile(
            r"\b(?:sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gsk_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,})\b"
        ),
        "[REDACTED_SECRET]",
    ),
    (
        "bearer_header",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        "Bearer [REDACTED_SECRET]",
    ),
    (
        "credential_assignment",
        re.compile(
            r"\b(password|passwd|pwd|secret|api[_\s-]?key|token)\s*[:=]\s*['\"]?[^\s,'\";]{4,}['\"]?",
            re.IGNORECASE,
        ),
        r"\1=[REDACTED_CREDENTIAL]",
    ),
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "pan_card",
        re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"),
        "[REDACTED_ID]",
    ),
    (
        "aadhaar_number",
        re.compile(r"\b\d{4}[\s-]\d{4}[\s-]\d{4}\b"),
        "[REDACTED_ID]",
    ),
    (
        "ifsc_code",
        re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b"),
        "[REDACTED_ID]",
    ),
    (
        "phone_number",
        re.compile(r"(?:\+91[\s-]?)?\b[6-9]\d{9}\b|\+\d{1,3}[\s-]?\d{3,4}[\s-]?\d{3,4}[\s-]?\d{3,4}"),
        "[REDACTED_PHONE]",
    ),
    (
        "long_account_number",
        re.compile(r"\b(?:a/c|acct|account\s*(?:no|number)?|bank\s*account)\s*[:#-]?\s*\d{8,18}\b", re.IGNORECASE),
        "[REDACTED_BANK_INFO]",
    ),
]


def scrub_pii(text: str | None) -> Tuple[str, List[str]]:
    """
    Redact PII and secrets from `text`.
    Returns `(scrubbed_text, list_of_redacted_categories)`.
    """
    if not text:
        return "", []
    cleaned = str(text)
    redacted_types: List[str] = []
    for label, pattern, replacement in _SCRUB_RULES:
        new_text, count = pattern.subn(replacement, cleaned)
        if count > 0:
            cleaned = new_text
            redacted_types.append(label)
    return cleaned, redacted_types


def scrub_dict_values(data: Any) -> Any:
    """Recursively scrub string values inside JSON-serializable dicts/lists."""
    if isinstance(data, str):
        cleaned, _ = scrub_pii(data)
        return cleaned
    if isinstance(data, list):
        return [scrub_dict_values(item) for item in data]
    if isinstance(data, dict):
        return {k: scrub_dict_values(v) for k, v in data.items()}
    return data
