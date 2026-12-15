"""
Tests for Scheduled Server Maintenance Countdown Broadcast endpoints:
- Public GET /api/v1/maintenance/status returns inactive by default with zero PII.
- Regular faculty cannot start, cancel, or read admin maintenance endpoints (403).
- Admin triggers a 10-min countdown -> public status reflects remaining_seconds & ready_for_shutdown=False.
- Once shutdown timestamp passes -> remaining_seconds=0 & ready_for_shutdown=True.
- Admin cancels alert -> inactive again, and activity_logs records both start & cancel events.
"""
from datetime import datetime, timedelta, timezone
import os
import sys

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from src.main import app
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token
from src.models.core import ActivityLog, FacultyProfile, MaintenanceAlert


@pytest.mark.asyncio
async def test_maintenance_alert_lifecycle(tmp_path):
    db_file = tmp_path / "maint_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    TestSession = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with TestSession() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    # Also point activity_logger's AsyncSessionLocal to our test DB
    import src.setup.activity_logger as al
    orig_session_local = al.AsyncSessionLocal
    al.AsyncSessionLocal = TestSession

    try:
        async with TestSession() as s:
            s.add_all([
                FacultyProfile(
                    email="admin@example.com",
                    full_name="Test Admin",
                    appraisal_role="admin",
                    is_active=True,
                ),
                FacultyProfile(
                    email="faculty@example.com",
                    full_name="Test Faculty",
                    appraisal_role="faculty",
                    school="SoCSEA",
                    is_active=True,
                ),
            ])
            await s.commit()

        admin_tok = create_access_token({"sub": "admin@example.com", "email": "admin@example.com", "appraisal_role": "admin", "roles": ["admin"]})
        fac_tok = create_access_token({"sub": "faculty@example.com", "email": "faculty@example.com", "appraisal_role": "faculty", "roles": ["faculty"]})
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
        fac_hdr = {"Authorization": f"Bearer {fac_tok}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Default inactive state (public, no auth required)
            r0 = await ac.get("/api/v1/maintenance/status")
            assert r0.status_code == 200
            d0 = r0.json()
            assert d0["is_active"] is False
            assert d0["remaining_seconds"] == 0
            assert d0["ready_for_shutdown"] is False
            assert "started_by" not in d0

            # 2. Faculty blocked from admin endpoints
            f_start = await ac.post("/api/v1/admin/maintenance/start", json={"duration_minutes": 10}, headers=fac_hdr)
            assert f_start.status_code == 403
            f_cancel = await ac.post("/api/v1/admin/maintenance/cancel", headers=fac_hdr)
            assert f_cancel.status_code == 403
            f_status = await ac.get("/api/v1/admin/maintenance/status", headers=fac_hdr)
            assert f_status.status_code == 403

            # 3. Admin starts a 10-minute maintenance alert
            r_start = await ac.post(
                "/api/v1/admin/maintenance/start",
                json={"duration_minutes": 10, "message": "Server update in 10 min. Save your work!"},
                headers=admin_hdr,
            )
            assert r_start.status_code == 200, r_start.text
            ds = r_start.json()
            assert ds["is_active"] is True
            assert ds["alert_id"]
            assert ds["duration_minutes"] == 10
            assert 585 <= ds["remaining_seconds"] <= 600
            assert ds["ready_for_shutdown"] is False
            assert ds["started_by"] == "admin@example.com"

            # 4. Public endpoint sees active alert WITHOUT exposing started_by
            r_pub = await ac.get("/api/v1/maintenance/status")
            assert r_pub.status_code == 200
            dp = r_pub.json()
            assert dp["is_active"] is True
            assert dp["alert_id"] == ds["alert_id"]
            assert dp["message"] == "Server update in 10 min. Save your work!"
            assert dp["ready_for_shutdown"] is False
            assert "started_by" not in dp

            # 5. Simulate countdown reaching 00:00 -> ready_for_shutdown becomes True
            async with TestSession() as s:
                row = (await s.execute(select(MaintenanceAlert).where(MaintenanceAlert.id == 1))).scalars().first()
                row.scheduled_shutdown_at = datetime.now(timezone.utc) - timedelta(seconds=5)
                await s.commit()

            r_ready = await ac.get("/api/v1/admin/maintenance/status", headers=admin_hdr)
            assert r_ready.status_code == 200
            dr = r_ready.json()
            assert dr["is_active"] is True
            assert dr["remaining_seconds"] == 0
            assert dr["ready_for_shutdown"] is True

            # 6. Admin cancels/clears maintenance alert
            r_cancel = await ac.post("/api/v1/admin/maintenance/cancel", headers=admin_hdr)
            assert r_cancel.status_code == 200
            assert r_cancel.json()["is_active"] is False

            r_after = await ac.get("/api/v1/maintenance/status")
            assert r_after.json()["is_active"] is False

            # 7. Verify activity_logs recorded both events
            async with TestSession() as s:
                logs = (await s.execute(select(ActivityLog))).scalars().all()
                types = {l.type for l in logs}
                assert "maintenance_scheduled" in types
                assert "maintenance_cancelled" in types
    finally:
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()
