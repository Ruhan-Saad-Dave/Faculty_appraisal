"""
Tests for Optimistic + Pessimistic Locking across PBAS write paths:
1. Two-tab draft save conflict on PUT /api/v1/appraisal/snapshot -> 409 Conflict, newer data preserved.
2. Stale submit conflict on POST /api/v1/appraisal/submit -> 409 Conflict; fresh version succeeds.
3. Backward compatibility when expected_version is omitted.
4. Two-admin concurrent edit conflict on PUT /api/v1/admin/form-schema/{code} and /fields -> 409 Conflict.
5. Pessimistic row lock helper attaches SELECT ... FOR UPDATE on PostgreSQL and no-ops on SQLite.
"""
import os
import sys
from types import SimpleNamespace

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from src.main import app
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token
from src.setup.locking import apply_row_lock
from src.models.core import AppraisalConfig, AppraisalSnapshot, Declaration, FacultyProfile, FormSectionDefinition
from src.models.non_teaching import NonTeachingAppraisal


def test_apply_row_lock_dialect_behavior():
    stmt = select(AppraisalSnapshot)

    pg_db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    pg_sql = str(apply_row_lock(stmt, pg_db).compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in pg_sql.upper()

    sq_db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    sq_sql = str(apply_row_lock(stmt, sq_db).compile(dialect=sqlite.dialect()))
    assert "FOR UPDATE" not in sq_sql.upper()


@pytest.mark.asyncio
async def test_optimistic_locking_snapshot_submit_and_form_schema(tmp_path):
    db_file = tmp_path / "lock_test.db"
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
                AppraisalConfig(academic_year="2026-2027", is_open=True),
                FacultyProfile(
                    email="admin_lock@example.com",
                    full_name="Lock Admin",
                    appraisal_role="admin",
                    is_active=True,
                ),
                FacultyProfile(
                    email="fac_lock@example.com",
                    full_name="Lock Faculty",
                    appraisal_role="faculty",
                    school="SoCSEA",
                    department="CSE",
                    is_active=True,
                ),
                FormSectionDefinition(
                    code="custom_lock_s_1",
                    form_family="custom_lock_2026",
                    part="Part A",
                    section_key="custom_lock_s_1",
                    title="Original Section Title",
                    max_marks=50,
                    fields=[{"key": "title", "label": "Title", "type": "text"}],
                    active=True,
                    order=1,
                    version=1,
                ),
            ])
            await s.commit()

        fac_tok = create_access_token({
            "sub": "fac_lock@example.com",
            "email": "fac_lock@example.com",
            "appraisal_role": "faculty",
            "roles": ["faculty"],
            "school": "SoCSEA",
        })
        adm_tok = create_access_token({
            "sub": "admin_lock@example.com",
            "email": "admin_lock@example.com",
            "appraisal_role": "admin",
            "roles": ["admin"],
        })
        fac_hdr = {"Authorization": f"Bearer {fac_tok}"}
        adm_hdr = {"Authorization": f"Bearer {adm_tok}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Initial draft save creates version=1
            r1 = await ac.put(
                "/api/v1/appraisal/snapshot",
                json={"academic_year": "2026-2027", "payload": {"form": {"note": "v1"}}},
                headers=fac_hdr,
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["version"] == 1

            # 2. Both Tab 1 and Tab 2 read version=1
            snap_get = await ac.get("/api/v1/appraisal/snapshot?academic_year=2026-2027", headers=fac_hdr)
            assert snap_get.status_code == 200
            assert snap_get.json()["version"] == 1

            # 3. Tab 2 saves with expected_version=1 -> bumps to version=2
            r_tab2 = await ac.put(
                "/api/v1/appraisal/snapshot",
                json={
                    "academic_year": "2026-2027",
                    "expected_version": 1,
                    "payload": {"form": {"note": "tab2-newer-work"}},
                },
                headers=fac_hdr,
            )
            assert r_tab2.status_code == 200
            assert r_tab2.json()["version"] == 2

            # 4. Tab 1 attempts stale save with expected_version=1 -> 409 Conflict!
            r_tab1_stale = await ac.put(
                "/api/v1/appraisal/snapshot",
                json={
                    "academic_year": "2026-2027",
                    "expected_version": 1,
                    "payload": {"form": {"note": "tab1-stale-overwrite"}},
                },
                headers=fac_hdr,
            )
            assert r_tab1_stale.status_code == 409
            assert "another tab" in r_tab1_stale.text.lower() or "version" in r_tab1_stale.text.lower()

            # Verify Tab 2's newer data was NOT overwritten
            snap_check = await ac.get("/api/v1/appraisal/snapshot?academic_year=2026-2027", headers=fac_hdr)
            assert snap_check.json()["payload"]["form"]["note"] == "tab2-newer-work"
            assert snap_check.json()["version"] == 2

            # 5. Legacy save without expected_version stays backward compatible -> version=3
            r_legacy = await ac.put(
                "/api/v1/appraisal/snapshot",
                json={"academic_year": "2026-2027", "payload": {"form": {"note": "legacy-v3"}}},
                headers=fac_hdr,
            )
            assert r_legacy.status_code == 200
            assert r_legacy.json()["version"] == 3

            # 6. Stale submit with expected_version=2 -> 409 Conflict!
            r_sub_stale = await ac.post(
                "/api/v1/appraisal/submit",
                json={
                    "academic_year": "2026-2027",
                    "expected_version": 2,
                    "form": {"note": "stale-submit"},
                    "totals": {"partATotal": 10, "partBTotal": 10, "grandTotal": 20},
                },
                headers=fac_hdr,
            )
            assert r_sub_stale.status_code == 409

            # 7. Fresh submit with expected_version=3 -> succeeds & bumps to version=4
            r_sub_ok = await ac.post(
                "/api/v1/appraisal/submit",
                json={
                    "academic_year": "2026-2027",
                    "expected_version": 3,
                    "form": {"note": "fresh-submit"},
                    "totals": {"partATotal": 10, "partBTotal": 10, "grandTotal": 20},
                },
                headers=fac_hdr,
            )
            assert r_sub_ok.status_code == 200, r_sub_ok.text
            assert r_sub_ok.json()["version"] == 4

            # 8. Admin Dynamic Form Schema optimistic locking
            f_ok = await ac.put(
                "/api/v1/admin/form-schema/custom_lock_s_1",
                json={"title": "Updated By Admin 2", "expected_version": 1},
                headers=adm_hdr,
            )
            assert f_ok.status_code == 200, f_ok.text
            assert f_ok.json()["version"] == 2

            # Admin 1 stale metadata edit -> 409 Conflict
            f_stale_meta = await ac.put(
                "/api/v1/admin/form-schema/custom_lock_s_1",
                json={"title": "Stale Overwrite By Admin 1", "expected_version": 1},
                headers=adm_hdr,
            )
            assert f_stale_meta.status_code == 409

            # Admin 1 stale fields edit -> 409 Conflict
            f_stale_fields = await ac.put(
                "/api/v1/admin/form-schema/custom_lock_s_1/fields",
                json={"fields": [{"key": "title", "label": "Stale", "type": "text"}], "expected_version": 1},
                headers=adm_hdr,
            )
            assert f_stale_fields.status_code == 409

            # Admin 1 refreshes & edits with version=2 -> succeeds & bumps to version=3
            f_ok2 = await ac.put(
                "/api/v1/admin/form-schema/custom_lock_s_1",
                json={"title": "Clean Update After Refresh", "expected_version": 2},
                headers=adm_hdr,
            )
            assert f_ok2.status_code == 200
            assert f_ok2.json()["version"] == 3
    finally:
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()


@pytest.mark.asyncio
async def test_reviewer_two_tab_reject_vs_approve_and_backward_regression_guard(tmp_path):
    """
    Verifies multi-tab concurrency control on Teaching reviewer endpoints:
    1. HOD Tab A rejects -> Tab B approving (with stale version OR without version) -> 409 Conflict;
       Director never sees a rejected form.
    2. HOD Tab A approves -> Tab B rejecting with stale version -> 409 Conflict (and without version -> 403).
    3. HOD approves -> Director approves (Pending Dean Review) -> HOD stale Tab B trying to approve
       again is blocked with 409 Conflict and NEVER regresses status backward to Pending Director Review.
    """
    db_file = tmp_path / "reviewer_lock_test.db"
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
                AppraisalConfig(academic_year="2026-2027", is_open=True),
                FacultyProfile(
                    email="fac_mech_a@example.com",
                    full_name="Faculty Mech A",
                    appraisal_role="faculty",
                    school="SoEMR",
                    department="Mechanical Engineering",
                    is_active=True,
                ),
                FacultyProfile(
                    email="fac_mech_b@example.com",
                    full_name="Faculty Mech B",
                    appraisal_role="faculty",
                    school="SoEMR",
                    department="Mechanical Engineering",
                    is_active=True,
                ),
                FacultyProfile(
                    email="hod_mech@example.com",
                    full_name="HOD Mech",
                    appraisal_role="hod",
                    school="SoEMR",
                    department="Mechanical Engineering",
                    is_active=True,
                ),
                FacultyProfile(
                    email="dir_soemr@example.com",
                    full_name="Director SoEMR",
                    appraisal_role="director",
                    school="SoEMR",
                    is_active=True,
                ),
                Declaration(
                    faculty_email="fac_mech_a@example.com",
                    academic_year="2026-2027",
                    status="Pending HOD Review",
                    version=1,
                ),
                Declaration(
                    faculty_email="fac_mech_b@example.com",
                    academic_year="2026-2027",
                    status="Pending HOD Review",
                    version=1,
                ),
            ])
            await s.commit()

        hod_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'hod_mech@example.com', 'email': 'hod_mech@example.com', 'appraisal_role': 'hod', 'roles': ['hod'], 'school': 'SoEMR', 'department': 'Mechanical Engineering'})}"}
        dir_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'dir_soemr@example.com', 'email': 'dir_soemr@example.com', 'appraisal_role': 'director', 'roles': ['director'], 'school': 'SoEMR'})}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # Scenario A: Tab A rejects first, then Tab B tries to approve
            r_rej = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_a@example.com",
                json={
                    "academic_year": "2026-2027",
                    "decision": "rejected",
                    "remarks": "Missing journal proofs",
                    "expected_version": 1,
                },
                headers=hod_hdr,
            )
            assert r_rej.status_code == 200, r_rej.text
            assert r_rej.json()["status"] == "HOD Rejected"
            assert r_rej.json()["declaration_version"] == 2

            # Tab B tries to approve with stale expected_version=1 -> 409 Conflict
            r_tab_b_stale = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_a@example.com",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 100,
                    "total_score": 100,
                    "remarks": "Approved from Tab B",
                    "expected_version": 1,
                },
                headers=hod_hdr,
            )
            assert r_tab_b_stale.status_code == 409

            # Even without expected_version, FSM guard blocks approving an already-rejected form -> 409
            r_tab_b_no_ver = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_a@example.com",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 100,
                    "total_score": 100,
                    "remarks": "Approved without version",
                },
                headers=hod_hdr,
            )
            assert r_tab_b_no_ver.status_code == 409

            # Scenario B: Tab A approves first -> Tab B tries to reject -> Director approves -> HOD stale approve blocked!
            r_app = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_b@example.com",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 120,
                    "total_score": 120,
                    "remarks": "Good teaching",
                    "expected_version": 1,
                },
                headers=hod_hdr,
            )
            assert r_app.status_code == 200, r_app.text
            assert r_app.json()["status"] == "Pending Director Review"
            assert r_app.json()["declaration_version"] == 2

            # Stale Tab B tries to reject with expected_version=1 -> 409 Conflict
            r_stale_rej = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_b@example.com",
                json={
                    "academic_year": "2026-2027",
                    "decision": "rejected",
                    "remarks": "Late reject from Tab B",
                    "expected_version": 1,
                },
                headers=hod_hdr,
            )
            assert r_stale_rej.status_code == 409

            # Stale Tab B tries to reject without expected_version -> 403 (no longer immediate superior)
            r_late_rej = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_b@example.com",
                json={
                    "academic_year": "2026-2027",
                    "decision": "rejected",
                    "remarks": "Late reject",
                },
                headers=hod_hdr,
            )
            assert r_late_rej.status_code == 403

            # Director approves (moves workflow to Pending Dean Review, version=3)
            r_dir = await ac.put(
                "/api/v1/appraisal-remarks/director/fac_mech_b@example.com",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 120,
                    "total_score": 120,
                    "remarks": "Director verified",
                    "expected_version": 2,
                },
                headers=dir_hdr,
            )
            assert r_dir.status_code == 200, r_dir.text
            assert r_dir.json()["status"] == "Pending Dean Review"
            assert r_dir.json()["declaration_version"] == 3

            # HOD stale tab tries to approve again (even without expected_version) -> MUST NOT regress status backward!
            r_regress = await ac.put(
                "/api/v1/appraisal-remarks/hod/fac_mech_b@example.com",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 50,
                    "total_score": 50,
                    "remarks": "Stale HOD overwrite attempt",
                },
                headers=hod_hdr,
            )
            assert r_regress.status_code == 409

            # Verify DB status stayed Pending Dean Review
            async with TestSession() as s:
                d_b = (await s.execute(select(Declaration).where(Declaration.faculty_email == "fac_mech_b@example.com"))).scalar_one()
                assert d_b.status == "Pending Dean Review"
                assert d_b.version == 3
    finally:
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()


@pytest.mark.asyncio
async def test_non_teaching_two_tab_concurrency_and_backward_regression_guard(tmp_path):
    """
    Verifies optimistic version locking + forward-only FSM guard on Non-Teaching reviews:
    1. RO Tab A rejects -> Tab B approving returns 409 Conflict.
    2. RO approves -> Registrar approves -> RO stale Tab B trying to approve or reject returns 409 Conflict.
    """
    db_file = tmp_path / "nt_lock_test.db"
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
                FacultyProfile(
                    email="ro_nt@example.com",
                    full_name="RO Admin",
                    appraisal_role="reporting_officer",
                    is_active=True,
                ),
                FacultyProfile(
                    email="reg_nt@example.com",
                    full_name="Registrar",
                    appraisal_role="registrar",
                    is_active=True,
                ),
                FacultyProfile(
                    email="staff_a@example.com",
                    full_name="Staff A",
                    appraisal_role="non_teaching_staff",
                    reporting_officer_email="ro_nt@example.com",
                    registrar_email="reg_nt@example.com",
                    reports_to_registrar=False,
                    is_active=True,
                ),
                FacultyProfile(
                    email="staff_b@example.com",
                    full_name="Staff B",
                    appraisal_role="non_teaching_staff",
                    reporting_officer_email="ro_nt@example.com",
                    registrar_email="reg_nt@example.com",
                    reports_to_registrar=False,
                    is_active=True,
                ),
                NonTeachingAppraisal(
                    staff_email="staff_a@example.com",
                    academic_year="2026-2027",
                    payload={"info": {"name": "Staff A"}},
                    status="Pending RO Review",
                    version=1,
                ),
                NonTeachingAppraisal(
                    staff_email="staff_b@example.com",
                    academic_year="2026-2027",
                    payload={"info": {"name": "Staff B"}},
                    status="Pending RO Review",
                    version=1,
                ),
            ])
            await s.commit()

        ro_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'ro_nt@example.com', 'email': 'ro_nt@example.com', 'appraisal_role': 'reporting_officer', 'roles': ['reporting_officer']})}"}
        reg_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'reg_nt@example.com', 'email': 'reg_nt@example.com', 'appraisal_role': 'registrar', 'roles': ['registrar']})}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. RO Tab A rejects Staff A -> Tab B approving MUST return 409 Conflict
            r_nt_rej = await ac.put(
                "/api/v1/non-teaching/review/staff_a@example.com",
                json={"academic_year": "2026-2027", "decision": "rejected", "remarks": "Incomplete tasks", "expected_version": 1},
                headers=ro_hdr,
            )
            assert r_nt_rej.status_code == 200, r_nt_rej.text
            assert r_nt_rej.json()["status"] == "Reporting Officer Rejected"
            assert r_nt_rej.json()["version"] == 2

            r_nt_tab_b = await ac.put(
                "/api/v1/non-teaching/review/staff_a@example.com",
                json={"academic_year": "2026-2027", "total_score": 80, "remarks": "Approved from stale tab"},
                headers=ro_hdr,
            )
            assert r_nt_tab_b.status_code == 409

            # 2. RO approves Staff B -> Registrar approves -> RO stale tab blocked from regressing status
            r_ro_ok = await ac.put(
                "/api/v1/non-teaching/review/staff_b@example.com",
                json={"academic_year": "2026-2027", "total_score": 78, "expected_version": 1},
                headers=ro_hdr,
            )
            assert r_ro_ok.status_code == 200, r_ro_ok.text
            assert r_ro_ok.json()["version"] == 2

            r_reg_ok = await ac.put(
                "/api/v1/non-teaching/review/staff_b@example.com",
                json={"academic_year": "2026-2027", "total_score": 82, "expected_version": 2},
                headers=reg_hdr,
            )
            assert r_reg_ok.status_code == 200, r_reg_ok.text
            assert r_reg_ok.json()["status"] == "Registrar Reviewed"
            assert r_reg_ok.json()["version"] == 3

            r_ro_regress = await ac.put(
                "/api/v1/non-teaching/review/staff_b@example.com",
                json={"academic_year": "2026-2027", "total_score": 40},
                headers=ro_hdr,
            )
            assert r_ro_regress.status_code == 409

            async with TestSession() as s:
                nt_b = (await s.execute(select(NonTeachingAppraisal).where(NonTeachingAppraisal.staff_email == "staff_b@example.com"))).scalar_one()
                assert nt_b.status == "Registrar Reviewed"
                assert nt_b.version == 3
    finally:
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()
