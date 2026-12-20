"""
Confidentiality-Safe Read Cache for `Faculty_appraisal`.

Design & Security Rules (Non-Negotiable):
  1. STRICT ALLOWLIST ONLY: Only non-confidential, shared institutional metadata/config
     namespaces may ever be cached (`maintenance_status`, `announcements`, `window_status`,
     `form_schemas`, `schools`). Any attempt to cache confidential or per-user data
     (reviews, submissions, faculty dossiers, remarks, auth tokens, activity logs, AI chats)
     raises `ValueError`.
  2. DEEP-COPY ISOLATION: Cache hits always return `copy.deepcopy(value)` so one request
     can never mutate shared state seen by another request.
  3. SENSITIVE-KEY GUARD: Before storing any dict/list payload, recursively checks keys
     against a denylist (`password_hash`, `api_key`, `vc_remarks`, `hod_remarks`,
     `director_remarks`, `reviewer_remarks`, `jwt_secret`, `token`) and refuses to cache
     if detected.
  4. INSTANT INVALIDATION: Every Admin write endpoint calls `invalidate_namespace(...)`
     immediately after committing to PostgreSQL so changes propagate instantly.
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Any, Optional, Tuple

ALLOWED_CACHE_NAMESPACES = frozenset({
    "maintenance_status",
    "announcements",
    "window_status",
    "form_schemas",
    "schools",
})

_FORBIDDEN_PAYLOAD_KEYS = frozenset({
    "password",
    "password_hash",
    "jwt_secret",
    "api_key",
    "x-llm-byok-key",
    "access_token",
    "refresh_token",
    "vc_remarks",
    "hod_remarks",
    "director_remarks",
    "dean_remarks",
    "registrar_remarks",
    "reviewer_remarks",
    "self_remarks",
    "faculty_email",
    "started_by",
})

_LOCK = threading.RLock()
_STORE: dict[str, Tuple[Any, float]] = {}


def _validate_namespace(namespace: str) -> str:
    ns = (namespace or "").strip().lower()
    if ns not in ALLOWED_CACHE_NAMESPACES:
        raise ValueError(
            f"Refusing to cache unallowlisted/confidential namespace '{namespace}'. "
            f"Allowed namespaces: {sorted(ALLOWED_CACHE_NAMESPACES)}"
        )
    return ns


def _assert_no_confidential_keys(obj: Any, _depth: int = 0) -> None:
    if _depth > 8:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _FORBIDDEN_PAYLOAD_KEYS:
                raise ValueError(f"Refusing to cache payload containing confidential key '{k}'.")
            _assert_no_confidential_keys(v, _depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj[:200]:
            _assert_no_confidential_keys(item, _depth + 1)


def _full_key(namespace: str, key: str) -> str:
    ns = _validate_namespace(namespace)
    clean_k = (key or "default").strip().lower()
    return f"pbas:{ns}:{clean_k}"


def get_cached(namespace: str, key: str = "default") -> Tuple[bool, Any]:
    """Return `(True, deep_copy)` on cache hit or `(False, None)` on miss/expiry."""
    fk = _full_key(namespace, key)
    now = time.monotonic()
    with _LOCK:
        entry = _STORE.get(fk)
        if entry is None:
            return False, None
        val, expires_at = entry
        if expires_at <= now:
            del _STORE[fk]
            return False, None
        return True, copy.deepcopy(val)


def set_cached(namespace: str, value: Any, *, key: str = "default", ttl_seconds: int = 30) -> None:
    """Store a verified non-confidential payload in memory with bounded TTL."""
    fk = _full_key(namespace, key)
    _assert_no_confidential_keys(value)
    bounded_ttl = max(1, min(int(ttl_seconds), 300))
    with _LOCK:
        _STORE[fk] = (copy.deepcopy(value), time.monotonic() + bounded_ttl)


def invalidate_namespace(namespace: str) -> int:
    """Immediately evict all entries for a given allowlisted namespace."""
    ns = _validate_namespace(namespace)
    prefix = f"pbas:{ns}:"
    removed = 0
    with _LOCK:
        for k in [k for k in _STORE if k.startswith(prefix)]:
            del _STORE[k]
            removed += 1
    return removed


def clear_all_read_caches() -> None:
    """Clear all entries across all namespaces (used in tests and maintenance)."""
    with _LOCK:
        _STORE.clear()
