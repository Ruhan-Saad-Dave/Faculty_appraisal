"""
End-to-end tests for the upgraded server-side Activity & Audit Logging system:
1. Security events (login_failed, unauthorized 401, forbidden 403) are persisted server-side.
2. Admin actions (user_created, user_updated, user_deleted, announcement_*, school_*, form_section_*, cycle_deleted) are persisted server-side.
3. Deleting a faculty user NEVER deletes their historical activity_logs entries, appends a rich
   `user_deleted` record with their preserved appraisal summary, and flags their logs with `target_deleted=True`.
4. Deleting an appraisal cycle NEVER deletes activity_logs for that year.
5. Unified `/api/v1/admin/activity-logs` filtering, deleted-only filter, and CSV export work cleanly.
"""
import asyncio
import os
import tempfile
from pathlib import Path

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles

# Allow SQLite compilation of JSONB when running locally without Postgres
@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "TEXT"


@pytest.mark.asyncio
async def test_audit_logging_and_deleted_user_preservation():
    from src.main import app
    from src.setup.database import AsyncSessionLocal, Base, engine
    from src.setup.local_auth import get_password_hash
    from src.models.core import FacultyProfile, AppraisalConfig, ActivityLog, Declaration, School
    from sqlalchemy import delete

    # Ensure tables exist (safe on SQLite & Postgres)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    admin_email = "audit_test_admin@example.com"
    fac_email = "audit_test_faculty@example.com"
    test_year = "2099-2100"

    async def _cleanup():
        async with AsyncSessionLocal() as db:
            for e in (admin_email, fac_email):
                await db.execute(delete(Declaration).where(Declaration.faculty_email == e))
                await db.execute(delete(FacultyProfile).where(FacultyProfile.email == e))
            await db.execute(delete(AppraisalConfig).where(AppraisalConfig.academic_year == test_year))
            # Remove test-only logs so repeated runs stay clean
            all_logs = (await db.execute(select(ActivityLog))).scalars().all()
            for lg in all_logs:
                blob = f"{lg.title} {lg.detail} {lg.meta} {lg.academic_year}"
                if admin_email in blob or fac_email in blob or test_year in blob or "audit_test_bad@" in blob:
                    await db.delete(lg)
            await db.commit()

    await _cleanup()

    try:
        async with AsyncSessionLocal() as db:
            db.add(AppraisalConfig(academic_year=test_year, is_open=True))
            db.add(FacultyProfile(
                email=admin_email,
                password_hash=get_password_hash("AdminPass123!"),
                full_name="Audit Test Admin",
                appraisal_role="super_admin",
                school="SoCSEA",
                department="IQAC",
                is_verified=True,
                is_active=True,
            ))
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Unauthorized access to admin logs -> logged as security 'unauthorized'
            unauth_res = await client.get("/api/v1/admin/activity-logs")
            assert unauth_res.status_code == 401

            # 2. Failed login attempt -> logged as security 'login_failed'
            bad_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "audit_test_bad@example.com", "password": "wrong"},
            )
            assert bad_login.status_code == 401

            # 3. Admin login -> logged as 'admin_login'
            os.environ["TWO_FACTOR_AUTH"] = "false"
            adm_login = await client.post(
                "/api/v1/auth/login",
                json={"email": admin_email, "password": "AdminPass123!"},
            )
            assert adm_login.status_code == 200, adm_login.text
            adm_tok = adm_login.json()["token"]
            adm_hdr = {"Authorization": f"Bearer {adm_tok}"}

            # 4. Admin creates a faculty user -> logged as 'user_created'
            create_res = await client.post(
                "/api/v1/admin/users",
                headers=adm_hdr,
                json={
                    "email": fac_email,
                    "full_name": "Dr. Audit Preserved",
                    "password": "FacPass123!",
                    "appraisal_role": "faculty",
                    "school": "SoCSEA",
                    "department": "Computer Science",
                },
            )
            assert create_res.status_code == 201, create_res.text

            # 5. Faculty logs in + saves draft -> logged as 'login' & 'save'
            fac_login = await client.post(
                "/api/v1/auth/login",
                json={"email": fac_email, "password": "FacPass123!"},
            )
            assert fac_login.status_code == 200, fac_login.text
            fac_hdr = {"Authorization": f"Bearer {fac_login.json()['token']}"}

            save_res = await client.put(
                "/api/v1/appraisal/snapshot",
                headers=fac_hdr,
                json={
                    "academic_year": test_year,
                    "payload": {"form": {"lectures": [{"course": "CS101", "score": 18}]}, "totals": {"grandTotal": 18}},
                },
            )
            assert save_res.status_code == 200, save_res.text

            # Add a declaration so deletion captures preserved appraisal summary
            async with AsyncSessionLocal() as db:
                db.add(Declaration(
                    faculty_email=fac_email,
                    academic_year=test_year,
                    part_a_total=80,
                    part_b_total=90,
                    part_c_total=15,
                    part_d_total=0,
                    grand_total=185,
                    status="Pending Director Review",
                ))
                await db.commit()

            # 6. Admin posts & deletes an announcement (super_admin now allowed!)
            ann_res = await client.post(
                "/api/v1/admin/announcements",
                headers=adm_hdr,
                json={"title": f"Audit Ann {test_year}", "body": "Testing logs", "audience": "all", "is_active": True, "send_email": False},
            )
            assert ann_res.status_code == 201, ann_res.text
            ann_id = ann_res.json()["id"]
            del_ann = await client.delete(f"/api/v1/admin/announcements/{ann_id}", headers=adm_hdr)
            assert del_ann.status_code == 200

            # 7. Admin DELETES the faculty user!
            del_res = await client.delete(f"/api/v1/admin/users/{fac_email}", headers=adm_hdr)
            assert del_res.status_code == 200, del_res.text

            # 8. Verify ALL historical logs for the deleted faculty user STILL EXIST and have target_deleted=True!
            logs_res = await client.get(
                f"/api/v1/admin/activity-logs?category=all&academic_year=all&search={fac_email}",
                headers=adm_hdr,
            )
            assert logs_res.status_code == 200, logs_res.text
            data = logs_res.json()
            types_found = {item["type"] for item in data["items"]}
            assert "user_created" in types_found, types_found
            assert "login" in types_found, types_found
            assert "save" in types_found, types_found
            assert "user_deleted" in types_found, types_found

            # Every log targeting the deleted user must be flagged target_deleted=True
            for item in data["items"]:
                assert item["target_deleted"] is True, item

            # Verify preserved appraisal summary was captured on user_deleted
            del_log = next(i for i in data["items"] if i["type"] == "user_deleted")
            assert any(test_year in s for s in del_log["meta"].get("preserved_appraisals", [])), del_log

            # Verify include_deleted_only=true returns those preserved logs
            del_only = await client.get(
                f"/api/v1/admin/activity-logs?include_deleted_only=true&search={fac_email}",
                headers=adm_hdr,
            )
            assert del_only.status_code == 200
            assert del_only.json()["total"] >= 4

            # 9. Verify security events were captured server-side
            sec_res = await client.get(
                "/api/v1/admin/activity-logs?category=security&academic_year=all",
                headers=adm_hdr,
            )
            assert sec_res.status_code == 200
            sec_types = {i["type"] for i in sec_res.json()["items"]}
            assert "login_failed" in sec_types
            assert "unauthorized" in sec_types

            # 10. Deleting the appraisal cycle must PRESERVE activity_logs and record cycle_deleted
            del_cyc = await client.delete(f"/api/v1/admin/appraisal-config/{test_year}", headers=adm_hdr)
            assert del_cyc.status_code == 200, del_cyc.text

            after_cyc = await client.get(
                f"/api/v1/admin/activity-logs?academic_year={test_year}",
                headers=adm_hdr,
            )
            assert after_cyc.status_code == 200
            after_types = {i["type"] for i in after_cyc.json()["items"]}
            assert "save" in after_types, "Deleting a cycle must NOT wipe activity_logs!"
            assert "cycle_deleted" in after_types

            # 11. Verify CSV export endpoint works and marks deleted user status
            csv_res = await client.get(
                f"/api/v1/admin/activity-logs/export?search={fac_email}",
                headers=adm_hdr,
            )
            assert csv_res.status_code == 200
            assert "text/csv" in csv_res.headers.get("content-type", "")
            assert "Deleted" in csv_res.text
            assert fac_email in csv_res.text
    finally:
        await _cleanup()
