"""
Tests for Dynamic Analytics Portal Access & Scope Policy API:
- Default seeded policy enables super_admin, admin, hr (scope='all') and disables vc, registrar, dean, director, hod.
- GET /api/v1/analytics-access/me reflects live policy per user role (future-proofing Appraisal-form-2.0).
- Regular faculty cannot access /api/v1/admin/analytics-access (403).
- Regular admin can read (can_edit=False) but CANNOT update /api/v1/admin/analytics-access (403).
- Super Admin CAN update role toggles & scopes; disabling super_admin is rejected (400); enabling faculty/non_teaching_staff is rejected (400); invalid scope is rejected (400).
- ActivityLog records 'analytics_access_updated' with change details.
"""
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
from src.models.core import ActivityLog, AnalyticsAccessPolicy, FacultyProfile


@pytest.mark.asyncio
async def test_analytics_access_policy_crud_and_guardrails(tmp_path):
    db_file = tmp_path / "analytics_policy_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    TestSession = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with TestSession() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    import src.setup.activity_logger as al
    orig_session_local = al.AsyncSessionLocal
    al.AsyncSessionLocal = TestSession

    try:
        async with TestSession() as s:
            s.add_all([
                FacultyProfile(email="sa@example.com", full_name="Super Admin", appraisal_role="super_admin", is_active=True),
                FacultyProfile(email="admin@example.com", full_name="Admin User", appraisal_role="admin", is_active=True),
                FacultyProfile(email="dir@example.com", full_name="Director SoCSEA", appraisal_role="director", school="SoCSEA", is_active=True),
                FacultyProfile(email="fac@example.com", full_name="Faculty User", appraisal_role="faculty", school="SoCSEA", is_active=True),
            ])
            await s.commit()

        sa_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'sa@example.com', 'email': 'sa@example.com', 'appraisal_role': 'super_admin', 'roles': ['super_admin']})}"}
        adm_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'admin@example.com', 'email': 'admin@example.com', 'appraisal_role': 'admin', 'roles': ['admin']})}"}
        dir_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'dir@example.com', 'email': 'dir@example.com', 'appraisal_role': 'director', 'roles': ['director'], 'school': 'SoCSEA'})}"}
        fac_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'fac@example.com', 'email': 'fac@example.com', 'appraisal_role': 'faculty', 'roles': ['faculty'], 'school': 'SoCSEA'})}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Faculty cannot read or write admin policy
            assert (await ac.get("/api/v1/admin/analytics-access", headers=fac_hdr)).status_code == 403
            assert (await ac.put("/api/v1/admin/analytics-access", headers=fac_hdr, json={"policies": [{"role": "director", "enabled": True, "scope": "school"}]})).status_code == 403

            # 2. Regular admin can read (can_edit=False), but CANNOT modify (403)
            r_adm = await ac.get("/api/v1/admin/analytics-access", headers=adm_hdr)
            assert r_adm.status_code == 200
            d_adm = r_adm.json()
            assert d_adm["can_edit"] is False
            by_role = {p["role"]: p for p in d_adm["policies"]}
            assert by_role["super_admin"]["enabled"] is True
            assert by_role["admin"]["enabled"] is True
            assert by_role["hr"]["enabled"] is True
            assert by_role["vc"]["enabled"] is False
            assert by_role["director"]["enabled"] is False
            assert by_role["director"]["scope"] == "school"

            r_adm_put = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=adm_hdr,
                json={"policies": [{"role": "director", "enabled": True, "scope": "school"}]},
            )
            assert r_adm_put.status_code == 403

            # 3. /analytics-access/me before enabling director
            me_dir_before = (await ac.get("/api/v1/analytics-access/me", headers=dir_hdr)).json()
            assert me_dir_before["allowed"] is False
            me_fac = (await ac.get("/api/v1/analytics-access/me", headers=fac_hdr)).json()
            assert me_fac["allowed"] is False
            me_sa = (await ac.get("/api/v1/analytics-access/me", headers=sa_hdr)).json()
            assert me_sa["allowed"] is True
            assert me_sa["scope"] == "all"

            # 4. Guardrails: Super Admin cannot disable super_admin, cannot enable faculty/non_teaching_staff, cannot set invalid scope
            r_lock = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=sa_hdr,
                json={"policies": [{"role": "super_admin", "enabled": False, "scope": "all"}]},
            )
            assert r_lock.status_code == 400

            r_fac_en = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=sa_hdr,
                json={"policies": [{"role": "faculty", "enabled": True, "scope": "school"}]},
            )
            assert r_fac_en.status_code == 400

            r_nt_en = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=sa_hdr,
                json={"policies": [{"role": "non_teaching_staff", "enabled": True, "scope": "school"}]},
            )
            assert r_nt_en.status_code == 400

            r_bad_scope = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=sa_hdr,
                json={"policies": [{"role": "director", "enabled": True, "scope": "invalid_scope"}]},
            )
            assert r_bad_scope.status_code == 400

            # 5. Super Admin enables director (scope='school') and dean (scope='division')
            r_upd = await ac.put(
                "/api/v1/admin/analytics-access",
                headers=sa_hdr,
                json={
                    "policies": [
                        {"role": "director", "enabled": True, "scope": "school"},
                        {"role": "dean", "enabled": True, "scope": "division"},
                    ]
                },
            )
            assert r_upd.status_code == 200, r_upd.text
            assert r_upd.json()["changed_count"] == 2

            # 6. /analytics-access/me immediately reflects the change for director
            me_dir_after = (await ac.get("/api/v1/analytics-access/me", headers=dir_hdr)).json()
            assert me_dir_after["allowed"] is True
            assert me_dir_after["role"] == "director"
            assert me_dir_after["scope"] == "school"
            assert me_dir_after["school"] == "SoCSEA"

            # 7. Audit log recorded analytics_access_updated
            async with TestSession() as s:
                logs = (
                    await s.execute(
                        select(ActivityLog).where(ActivityLog.type == "analytics_access_updated")
                    )
                ).scalars().all()
                assert len(logs) == 1
                assert "director=ON(school)" in logs[0].detail
                assert "dean=ON(division)" in logs[0].detail
    finally:
        al.AsyncSessionLocal = orig_session_local
        app.dependency_overrides.clear()
        await engine.dispose()
