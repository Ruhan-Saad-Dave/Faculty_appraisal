"""
Cache Confidentiality & Anti-Leak Security Tests (`Faculty_appraisal`):
  1. Every `/api/*` response MUST return `Cache-Control: no-store, no-cache, must-revalidate, private`,
     `Pragma: no-cache`, and `Vary: Authorization` so shared proxies & cabin browsers never cache confidential data.
  2. `read_cache.py` strictly rejects unallowlisted/confidential namespaces (`reviews`, `submissions`,
     `dossiers`, `users`, `activity_logs`, `llm_responses`) and payloads containing sensitive keys
     (`vc_remarks`, `hod_remarks`, `password_hash`, `api_key`, `faculty_email`).
  3. Cache hits return deep copies (mutation isolation) and Admin writes (`maintenance/start` & `cancel`)
     instantly invalidate the public `maintenance_status` cache with zero stale reads.
"""
import os
import sys

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from src.main import app
from src.models.core import FacultyProfile
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token
from src.setup.read_cache import (
    clear_all_read_caches,
    get_cached,
    set_cached,
)


def test_read_cache_blocks_confidential_namespaces_and_sensitive_keys():
    clear_all_read_caches()
    try:
        # 1. Confidential namespaces MUST raise ValueError
        for forbidden_ns in ("reviews", "submissions", "dossiers", "users", "activity_logs", "llm_sessions"):
            with pytest.raises(ValueError):
                set_cached(forbidden_ns, {"ok": True})
            with pytest.raises(ValueError):
                get_cached(forbidden_ns)

        # 2. Sensitive/PII keys inside even an allowlisted namespace MUST raise ValueError
        for bad_payload in (
            {"vc_remarks": "Confidential VC note"},
            {"nested": {"hod_remarks": "Private HOD review"}},
            {"items": [{"faculty_email": "prof@dypiu.ac.in"}]},
            {"password_hash": "bcrypt$..."},
            {"api_key": "sk-secret"},
            {"started_by": "admin@dypiu.ac.in"},
        ):
            with pytest.raises(ValueError):
                set_cached("announcements", bad_payload, key="test")

        # 3. Allowlisted non-confidential payload caches cleanly and returns isolated deep copies
        set_cached("announcements", {"items": [{"title": "Open"}]}, key="active", ttl_seconds=30)
        hit, val1 = get_cached("announcements", "active")
        assert hit is True
        val1["items"].append({"title": "MUTATED"})
        hit2, val2 = get_cached("announcements", "active")
        assert hit2 is True
        assert len(val2["items"]) == 1  # Original cached copy unaffected!
    finally:
        clear_all_read_caches()


@pytest.mark.asyncio
async def test_api_http_no_store_headers_and_instant_maintenance_invalidation(tmp_path):
    db_file = tmp_path / "cache_conf_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    TestSession = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with TestSession() as session:
            yield session

    import src.setup.activity_logger as al
    orig_session_local = al.AsyncSessionLocal
    al.AsyncSessionLocal = TestSession
    app.dependency_overrides[get_db] = override_get_db
    clear_all_read_caches()

    try:
        async with TestSession() as s:
            s.add(FacultyProfile(email="admin@example.com", full_name="Admin", appraisal_role="admin", is_active=True))
            await s.commit()

        adm_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'admin@example.com', 'email': 'admin@example.com', 'appraisal_role': 'admin', 'roles': ['admin']})}"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Public maintenance endpoint warms cache AND sets Cache-Control: no-store, private + Vary: Authorization
            r_pub1 = await ac.get("/api/v1/maintenance/status")
            assert r_pub1.status_code == 200
            assert r_pub1.json()["is_active"] is False
            cc = r_pub1.headers.get("cache-control", "").lower()
            assert "no-store" in cc and "private" in cc
            assert r_pub1.headers.get("pragma", "").lower() == "no-cache"
            assert "authorization" in r_pub1.headers.get("vary", "").lower()

            # 2. Admin starts maintenance -> MUST instantly invalidate public cache (zero stale read!)
            r_start = await ac.post(
                "/api/v1/admin/maintenance/start",
                headers=adm_hdr,
                json={"duration_minutes": 10, "message": "Upgrade in 10 min"},
            )
            assert r_start.status_code == 200
            assert "no-store" in r_start.headers.get("cache-control", "").lower()

            r_pub2 = await ac.get("/api/v1/maintenance/status")
            assert r_pub2.status_code == 200
            assert r_pub2.json()["is_active"] is True
            assert "started_by" not in r_pub2.json()  # Admin identity never exposed publicly or cached

            # 3. Admin cancels maintenance -> instantly reflected on next public GET
            r_cancel = await ac.post("/api/v1/admin/maintenance/cancel", headers=adm_hdr)
            assert r_cancel.status_code == 200
            r_pub3 = await ac.get("/api/v1/maintenance/status")
            assert r_pub3.status_code == 200
            assert r_pub3.json()["is_active"] is False
    finally:
        clear_all_read_caches()
        al.AsyncSessionLocal = orig_session_local
        app.dependency_overrides.clear()
        await engine.dispose()
