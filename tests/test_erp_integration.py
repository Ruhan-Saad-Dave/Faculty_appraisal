"""
Unit & Security Tests for Future-Ready College ERP Auto-Fill Integration (`Faculty_appraisal`).

Verifies:
  1. Disabled by default (`ERP_SYNC_ENABLED=false`) -> `/prefill/push` and `/sync` fail safely with `503`.
  2. Missing or wrong `X-ERP-API-Key` rejected with `401`.
  3. Valid ERP push performs idempotent upsert (same `external_record_id` updates in place with zero duplicates).
  4. Faculty `GET /api/v1/erp/prefill/my` enforces strict Anti-IDOR isolation (Faculty B never sees Faculty A's ERP rows).
  5. Regular faculty cannot trigger `/api/v1/erp/sync/{email}` (`403`).
  6. `activity_logs` records `erp_prefill_pushed` and `erp_sync_triggered`.
"""
import os
import sys

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.main import app
from src.models.core import ActivityLog, ErpPrefillRecord, FacultyProfile
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token


@pytest.mark.asyncio
async def test_erp_integration_security_idempotency_and_anti_idor(tmp_path, monkeypatch):
    db_file = tmp_path / "erp_test.db"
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

    async with TestSession() as db:
        db.add_all([
            FacultyProfile(email="alice@dypiu.ac.in", full_name="Dr. Alice", school="SoCSEA", department="CSE", appraisal_role="faculty", is_active=True),
            FacultyProfile(email="bob@dypiu.ac.in", full_name="Dr. Bob", school="SoCSEA", department="CSE", appraisal_role="faculty", is_active=True),
            FacultyProfile(email="admin@dypiu.ac.in", full_name="Admin", school="SoCSEA", department="IT", appraisal_role="super_admin", is_active=True),
        ])
        await db.commit()

    fac_a_tok = create_access_token({"sub": "alice@dypiu.ac.in", "email": "alice@dypiu.ac.in", "roles": ["faculty"], "appraisal_role": "faculty"})
    fac_b_tok = create_access_token({"sub": "bob@dypiu.ac.in", "email": "bob@dypiu.ac.in", "roles": ["faculty"], "appraisal_role": "faculty"})
    admin_tok = create_access_token({"sub": "admin@dypiu.ac.in", "email": "admin@dypiu.ac.in", "roles": ["super_admin", "admin"], "appraisal_role": "super_admin"})

    sample_payload = {
        "items": [
            {
                "faculty_email": "alice@dypiu.ac.in",
                "academic_year": "2026-2027",
                "erp_source": "erp_timetable",
                "section_code": "part_a_courses",
                "external_record_id": "TT-2026-CS301",
                "fields": {"course_name": "CS301 Operating Systems", "semester": "Odd", "hours_allotted": 45, "hours_taken": 44},
                "is_read_only": True,
            }
        ]
    }

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Disabled by default -> 503
            monkeypatch.setenv("ERP_SYNC_ENABLED", "false")
            st_off = await client.get("/api/v1/erp/status")
            assert st_off.status_code == 200
            assert st_off.json()["enabled"] is False

            r_disabled = await client.post("/api/v1/erp/prefill/push", json=sample_payload)
            assert r_disabled.status_code == 503

            # 2. Enable ERP + wrong/missing webhook key -> 401
            monkeypatch.setenv("ERP_SYNC_ENABLED", "true")
            monkeypatch.setenv("ERP_WEBHOOK_SECRET", "erp-super-secret-token-2026")

            r_no_key = await client.post("/api/v1/erp/prefill/push", json=sample_payload)
            assert r_no_key.status_code == 401

            r_bad_key = await client.post(
                "/api/v1/erp/prefill/push",
                json=sample_payload,
                headers={"X-ERP-API-Key": "wrong-secret"},
            )
            assert r_bad_key.status_code == 401

            # 3. Valid push creates record; second push with same external_record_id updates idempotently!
            r_ok1 = await client.post(
                "/api/v1/erp/prefill/push",
                json=sample_payload,
                headers={"X-ERP-API-Key": "erp-super-secret-token-2026"},
            )
            assert r_ok1.status_code == 200
            assert r_ok1.json()["created"] == 1
            assert r_ok1.json()["updated"] == 0

            sample_payload["items"][0]["fields"]["hours_taken"] = 45
            r_ok2 = await client.post(
                "/api/v1/erp/prefill/push",
                json=sample_payload,
                headers={"X-ERP-API-Key": "erp-super-secret-token-2026"},
            )
            assert r_ok2.status_code == 200
            assert r_ok2.json()["created"] == 0
            assert r_ok2.json()["updated"] == 1

            # 4. Anti-IDOR: Alice sees her ERP record with updated hours=45; Bob sees 0 records
            r_alice = await client.get("/api/v1/erp/prefill/my?academic_year=2026-2027", headers={"Authorization": f"Bearer {fac_a_tok}"})
            assert r_alice.status_code == 200
            assert r_alice.json()["total_records"] == 1
            assert r_alice.json()["sections"]["part_a_courses"][0]["fields"]["hours_taken"] == 45
            assert r_alice.json()["sections"]["part_a_courses"][0]["is_read_only"] is True

            r_bob = await client.get("/api/v1/erp/prefill/my?academic_year=2026-2027", headers={"Authorization": f"Bearer {fac_b_tok}"})
            assert r_bob.status_code == 200
            assert r_bob.json()["total_records"] == 0

            # 5. Regular faculty blocked from admin pull sync (403); Admin allowed (200)
            r_fac_sync = await client.post("/api/v1/erp/sync/alice@dypiu.ac.in", headers={"Authorization": f"Bearer {fac_a_tok}"})
            assert r_fac_sync.status_code == 403

            r_adm_sync = await client.post("/api/v1/erp/sync/alice@dypiu.ac.in", headers={"Authorization": f"Bearer {admin_tok}"})
            assert r_adm_sync.status_code == 200

            # 6. Verify audit logs recorded
            async with TestSession() as db:
                logs = (await db.execute(select(ActivityLog))).scalars().all()
                types = {lg.type for lg in logs}
                assert "erp_prefill_pushed" in types
                assert "erp_sync_triggered" in types
    finally:
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()
