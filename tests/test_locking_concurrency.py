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
from src.models.core import AppraisalConfig, AppraisalSnapshot, FacultyProfile, FormSectionDefinition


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
