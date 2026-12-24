"""
Pluggable College ERP Integration Adapter & Field-Mapping Contract (`Faculty_appraisal`).

Designed so future developers can connect ANY institutional ERP (HRMS, Timetable/Workload,
Leave Management, Research Grants, Finance) into PBAS without modifying core appraisal
scoring, locking, or Dynamic Form logic.

Activation (disabled safely by default):
  ERP_SYNC_ENABLED=true
  ERP_BASE_URL=https://erp.dypiu.ac.in/api
  ERP_API_KEY=<service-bearer-token>
  ERP_WEBHOOK_SECRET=<shared-secret-for-push-webhooks>
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import hmac
import os
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field


def is_erp_sync_enabled() -> bool:
    return os.getenv("ERP_SYNC_ENABLED", "false").strip().lower() in ("1", "true", "yes")


def verify_erp_webhook_secret(provided_key: Optional[str]) -> bool:
    """Constant-time verification of `X-ERP-API-Key` against `ERP_WEBHOOK_SECRET`."""
    expected = (os.getenv("ERP_WEBHOOK_SECRET") or "").strip()
    if not expected or not provided_key:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided_key.strip().encode("utf-8"))


# ---------------------------------------------------------------------------
# Section-Agnostic ERP Data Contract (Works for Built-In & Dynamic Forms!)
# ---------------------------------------------------------------------------

class ErpPrefillItem(BaseModel):
    faculty_email: str = Field(..., min_length=3, max_length=255)
    academic_year: str = Field(..., min_length=4, max_length=32)
    erp_source: str = Field(..., min_length=2, max_length=64, description="e.g. erp_timetable, erp_hrms, erp_leave")
    section_code: str = Field(..., min_length=2, max_length=120, description="Built-in or Dynamic Form section_code")
    external_record_id: str = Field(..., min_length=1, max_length=160, description="Stable ERP primary key for idempotent upsert")
    fields: Dict[str, Any] = Field(default_factory=dict, description="Key/value map matching target section columns")
    is_read_only: bool = Field(default=False, description="True if ERP is authoritative and faculty cannot edit")


class ErpPrefillPushRequest(BaseModel):
    items: List[ErpPrefillItem] = Field(..., min_length=1, max_length=200)


# ---------------------------------------------------------------------------
# Pluggable ERP Pull Adapter Interface
# ---------------------------------------------------------------------------

class BaseErpAdapter(ABC):
    """Implement this interface when the college ERP exposes pull REST endpoints."""

    @abstractmethod
    async def fetch_faculty_records(self, faculty_email: str, academic_year: str) -> List[ErpPrefillItem]:
        """Fetch normalized ERP prefill items for a single faculty member + academic year."""


class NullErpAdapter(BaseErpAdapter):
    """Default safe no-op adapter when ERP_BASE_URL is not configured yet."""

    async def fetch_faculty_records(self, faculty_email: str, academic_year: str) -> List[ErpPrefillItem]:
        return []


class HttpErpAdapter(BaseErpAdapter):
    """
    Ready-to-configure REST/JSON ERP pull adapter.
    Future devs only need to adjust the endpoint path and JSON-to-ErpPrefillItem mapper
    once the college ERP API contract is finalized.
    """

    def __init__(self, base_url: str, api_key: str = "", timeout_seconds: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    async def fetch_faculty_records(self, faculty_email: str, academic_year: str) -> List[ErpPrefillItem]:
        headers: Dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        url = f"{self.base_url}/pbas/prefill"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(
                url,
                params={"faculty_email": faculty_email, "academic_year": academic_year},
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()

        raw_items = data.get("items") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        return [ErpPrefillItem.model_validate(item) for item in raw_items]


def get_erp_adapter() -> BaseErpAdapter:
    base_url = (os.getenv("ERP_BASE_URL") or "").strip()
    if is_erp_sync_enabled() and base_url:
        return HttpErpAdapter(
            base_url=base_url,
            api_key=(os.getenv("ERP_API_KEY") or "").strip(),
        )
    return NullErpAdapter()
