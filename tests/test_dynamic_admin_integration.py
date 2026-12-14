"""
End-to-end test proving Dynamic Form submissions flow accurately into:
1. custom_section_rows (extracting 'Faculty Score' column — never 0)
2. declarations (server-computed part_a_total / part_b_total / grand_total even when totals={})
3. GET /api/v1/dashboard/subordinates (is_dynamic_form=True, true dynamic max marks, dynamic_parts)
4. GET /api/v1/admin/stats (by_form_family includes custom form count & avg score)
5. GET /api/v1/admin/export/submissions (CSV includes form_family & part_breakdown)
"""
import os
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "TEXT"


@pytest.mark.asyncio
async def test_dynamic_form_flows_into_admin_marks_stats_and_export():
    from src.main import app
    from src.setup.database import AsyncSessionLocal, Base, engine
    from src.setup.local_auth import get_password_hash
    from src.models.core import (
        FacultyProfile, AppraisalConfig, School, FormSectionDefinition,
        CustomSectionRow, Declaration, AppraisalSnapshot, ActivityLog,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    adm_email = "dyn_admin_int@example.com"
    fac_email = "dyn_fac_int@example.com"
    fam = "custom_admin_int_2026"
    school_code = "SoDYNINT"
    yr = "2026-2027"
    sec_a = f"{fam}_s_parta"
    sec_b = f"{fam}_s_partb"

    async def _cleanup():
        async with AsyncSessionLocal() as db:
            for model, col in [
                (Declaration, Declaration.faculty_email),
                (AppraisalSnapshot, AppraisalSnapshot.faculty_email),
                (CustomSectionRow, CustomSectionRow.faculty_email),
            ]:
                await db.execute(delete(model).where(col == fac_email))
            await db.execute(delete(FacultyProfile).where(FacultyProfile.email.in_([adm_email, fac_email])))
            await db.execute(delete(FormSectionDefinition).where(FormSectionDefinition.form_family == fam))
            await db.execute(delete(School).where(School.code == school_code))
            await db.execute(delete(AppraisalConfig).where(AppraisalConfig.academic_year == yr))
            await db.commit()

    await _cleanup()
    try:
        async with AsyncSessionLocal() as db:
            db.add(AppraisalConfig(academic_year=yr, is_open=True))
            db.add(School(
                code=school_code,
                full_name="School of Dynamic Admin Integration",
                track="engineering",
                has_hod=False,
                has_director=True,
                approval_chain=["director", "dean", "vc"],
                departments=[],
                default_form=fam,
                form_variant=fam,
                form_type=fam,
                form_label="Dynamic Admin Integration Form",
                active=True,
                order=95,
            ))
            db.add_all([
                FormSectionDefinition(
                    code=sec_a, form_family=fam, family_label="Dynamic Admin Integration Form",
                    part="Part A", section_key=sec_a, title="Teaching Dynamic", max_marks=60.0,
                    active=True, order=0, registrar_part=False,
                    fields=[{
                        "id": "f_a", "key": "f_a", "label": "Teaching", "type": "table",
                        "maxMarks": 60, "order": 0, "active": True,
                        "columns": [
                            {"name": "Course", "key": "Course", "type": "text", "order": 0, "active": True},
                            {"name": "Faculty Score", "key": "Faculty Score", "type": "integer", "maxMarks": 60, "locked": True, "order": 1, "active": True},
                        ],
                    }],
                ),
                FormSectionDefinition(
                    code=sec_b, form_family=fam, family_label="Dynamic Admin Integration Form",
                    part="Part B", section_key=sec_b, title="Research Dynamic", max_marks=40.0,
                    active=True, order=1, registrar_part=False,
                    fields=[{
                        "id": "f_b", "key": "f_b", "label": "Research", "type": "table",
                        "maxMarks": 40, "order": 0, "active": True,
                        "columns": [
                            {"name": "Paper", "key": "Paper", "type": "text", "order": 0, "active": True},
                            {"name": "Faculty Score", "key": "Faculty Score", "type": "integer", "maxMarks": 40, "locked": True, "order": 1, "active": True},
                        ],
                    }],
                ),
            ])
            db.add_all([
                FacultyProfile(
                    email=adm_email, password_hash=get_password_hash("Pass123!"),
                    full_name="Dyn Admin", appraisal_role="admin", school=school_code,
                    is_verified=True, is_active=True,
                ),
                FacultyProfile(
                    email=fac_email, password_hash=get_password_hash("Pass123!"),
                    full_name="Dr. Dyn Faculty", appraisal_role="faculty", school=school_code,
                    department="BioTech", is_verified=True, is_active=True,
                ),
            ])
            await db.commit()

        os.environ["TWO_FACTOR_AUTH"] = "false"
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            fac_tok = (await client.post("/api/v1/auth/login", json={"email": fac_email, "password": "Pass123!"})).json()["token"]
            adm_tok = (await client.post("/api/v1/auth/login", json={"email": adm_email, "password": "Pass123!"})).json()["token"]
            fac_hdr = {"Authorization": f"Bearer {fac_tok}"}
            adm_hdr = {"Authorization": f"Bearer {adm_tok}"}

            # Submit dynamic form intentionally sending totals={} to prove backend computes authoritative scores
            sub_res = await client.post(
                "/api/v1/appraisal/submit",
                headers=fac_hdr,
                json={
                    "academic_year": yr,
                    "form_family": fam,
                    "form": {
                        "form_family": fam,
                        sec_a: [
                            {"Course": "BT101", "Faculty Score": "28"},
                            {"Course": "BT202", "Faculty Score": "24"},
                        ],
                        sec_b: [
                            {"Paper": "Nature Biotech Paper", "Faculty Score": "35"},
                        ],
                    },
                    "totals": {},
                },
            )
            assert sub_res.status_code == 200, sub_res.text

            # 1. Verify custom_section_rows stored real scores (28, 24, 35 — NOT 0!)
            async with AsyncSessionLocal() as db:
                crows = (await db.execute(
                    select(CustomSectionRow).where(CustomSectionRow.faculty_email == fac_email)
                )).scalars().all()
                scores = sorted(float(r.score) for r in crows)
                assert scores == [24.0, 28.0, 35.0], scores

            # 2. Verify Admin Marks (/dashboard/subordinates) returns real totals (52 + 35 = 87) & true max (100, NOT 575!)
            marks_res = await client.get(f"/api/v1/dashboard/subordinates?academic_year={yr}", headers=adm_hdr)
            assert marks_res.status_code == 200, marks_res.text
            fac_row = next(r for r in marks_res.json() if r["email"] == fac_email)
            assert fac_row["is_dynamic_form"] is True
            assert fac_row["form_family"] == fam
            assert fac_row["part_a_total"] == 52.0
            assert fac_row["part_b_total"] == 35.0
            assert fac_row["grand_total"] == 87.0
            assert fac_row["faculty_total_max"] == 100.0
            assert len(fac_row["dynamic_parts"]) == 2

            # 3. Verify Admin Overview Stats includes by_form_family for our custom form
            stats_res = await client.get(f"/api/v1/admin/stats?academic_year={yr}", headers=adm_hdr)
            assert stats_res.status_code == 200, stats_res.text
            by_fam = stats_res.json().get("by_form_family", [])
            fam_entry = next(f for f in by_fam if f["form_family"] == fam)
            assert fam_entry["is_custom"] is True
            assert fam_entry["submitted_count"] == 1
            assert fam_entry["avg_grand_total"] == 87.0

            # 4. Verify CSV submission export includes form_family & part_breakdown
            csv_res = await client.get(f"/api/v1/admin/export/submissions?academic_year={yr}", headers=adm_hdr)
            assert csv_res.status_code == 200, csv_res.text
            assert fam in csv_res.text
            assert "Part A: 52.0/60.0" in csv_res.text
            assert "Part B: 35.0/40.0" in csv_res.text
    finally:
        await _cleanup()
