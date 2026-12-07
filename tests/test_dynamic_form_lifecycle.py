"""
End-to-end multi-year lifecycle test for the Dynamic Form Builder feature.

Verifies locally (no external/production calls):
1. Past academic year (2025-2026) Standard appraisal submission is saved.
2. Admin creates a brand-new custom form family (`custom_lifecycle_2026`) with:
   - Custom Part A table section (auto_serial, score column)
   - Custom Part B matrix section (layout="matrix", row_headers)
   - Custom Registrar Part (`registrar_part=True`)
3. Admin assigns the custom form to a school (`SoCSEA_DYN`).
4. ETag / HTTP 304 schema caching works and rotates when admin updates fields.
5. Faculty saves draft & submits 2026-2027 appraisal using the custom form.
6. Multi-year isolation: 2025-2026 Standard snapshot & declaration remain untouched.
7. Full reviewer chain (Director -> Dean -> Registrar Part D -> VC) completes on the custom form.
8. Schema evolution safety:
   - Renaming an existing field key is rejected with 400 (key lock).
   - Adding a new field succeeds and updates the ETag.
   - Archiving the form family preserves all historical 2026-2027 snapshots, rows, and reviews.
"""

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, delete

from src.main import app
from src.setup.database import AsyncSessionLocal
from src.setup.dependencies import get_current_user, User
from src.setup.local_auth import get_password_hash
from src.api.v1.appraisal import invalidate_form_schema_cache
from src.models.core import (
    FacultyProfile,
    School,
    FormSectionDefinition,
    CustomSectionRow,
    AppraisalSnapshot,
    Declaration,
    AppraisalReview,
    ReviewerSnapshot,
)


@pytest.mark.asyncio
async def test_dynamic_form_multi_year_full_lifecycle():
    fam = "custom_lifecycle_2026"
    school_code = "SoTEST"
    fac_email = "dyn_lifecycle_fac@test.com"
    sec_a = "custom_dyn_lc_part_a"
    sec_b = "custom_dyn_lc_matrix_b"
    sec_reg = "custom_dyn_lc_reg_d"
    transport = ASGITransport(app=app)

    async def _cleanup():
        app.dependency_overrides.clear()
        async with AsyncSessionLocal() as db:
            for model, col in [
                (Declaration, Declaration.faculty_email),
                (AppraisalSnapshot, AppraisalSnapshot.faculty_email),
                (AppraisalReview, AppraisalReview.faculty_email),
                (ReviewerSnapshot, ReviewerSnapshot.faculty_email),
                (CustomSectionRow, CustomSectionRow.faculty_email),
                (FacultyProfile, FacultyProfile.email),
            ]:
                await db.execute(delete(model).where(col == fac_email))
            await db.execute(delete(FormSectionDefinition).where(FormSectionDefinition.form_family == fam))
            await db.execute(delete(School).where(School.code == school_code))
            await db.commit()
        invalidate_form_schema_cache()

    await _cleanup()

    try:
        # Seed school (initially Standard) and faculty user
        async with AsyncSessionLocal() as db:
            db.add(School(
                code=school_code,
                full_name="School of Dynamic Testing",
                track="engineering",
                has_hod=False,
                has_director=True,
                approval_chain=["director", "dean", "vc"],
                departments=[],
                default_form="standard",
                form_variant="standard",
                form_type="FORM_A",
                form_label="Standard Appraisal",
                active=True,
                order=99,
            ))
            db.add(FacultyProfile(
                email=fac_email,
                password_hash=get_password_hash("StrongPass123!"),
                full_name="Dynamic Lifecycle Faculty",
                appraisal_role="faculty",
                school=school_code,
                department="Testing",
                is_verified=True,
                is_active=True,
            ))
            await db.commit()

        # ── Step 1: Faculty submits 2025-2026 legacy Standard appraisal ──────
        app.dependency_overrides[get_current_user] = lambda: User(
            id="fac-lc-id", email=fac_email, roles=["faculty"], school=school_code, department="Testing"
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            legacy_snap = await client.put(
                "/api/v1/appraisal/snapshot",
                json={
                    "academic_year": "2025-2026",
                    "payload": {
                        "form": {"lectures": [{"course": "CS101", "self_score": 18}]},
                        "totals": {"partATotal": 80, "partBTotal": 120, "grandTotal": 200},
                    },
                },
            )
            assert legacy_snap.status_code == 200, legacy_snap.text

            legacy_sub = await client.post(
                "/api/v1/appraisal/submit",
                json={
                    "academic_year": "2025-2026",
                    "form": {"lectures": [{"course": "CS101", "self_score": 18}]},
                    "totals": {"partATotal": 80, "partBTotal": 120, "grandTotal": 200},
                },
            )
            assert legacy_sub.status_code == 200, legacy_sub.text

        # ── Step 2: Admin builds custom form family (Table + Matrix + Registrar Part) ─
        app.dependency_overrides[get_current_user] = lambda: User(
            id="admin-lc-id", email="admin_lc@test.com", roles=["super_admin"]
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 2a. Part A standard table section
            res_a = await client.post(
                "/api/v1/admin/form-schema",
                json={
                    "code": sec_a,
                    "form_family": fam,
                    "family_label": "Dynamic Lifecycle 2026 Form",
                    "part": "Part A",
                    "title": "Course Delivery 2026",
                    "max_marks": 50.0,
                    "order": 1,
                    "part_guideline": "Attach attendance registers for each course.",
                    "fields": [
                        {
                            "id": "tbl_a",
                            "key": "course_delivery",
                            "label": "Course Delivery Table",
                            "type": "table",
                            "auto_serial": True,
                            "max_marks": 50.0,
                            "columns": [
                                {"id": "c1", "key": "course_name", "name": "course_name", "label": "Course", "type": "text", "required": True},
                                {"id": "c2", "key": "faculty_score", "name": "faculty_score", "label": "Faculty Score", "type": "number", "max_marks": 50.0},
                            ],
                        }
                    ],
                },
            )
            assert res_a.status_code in (200, 201), res_a.text

            # 2b. Part B matrix table section
            res_b = await client.post(
                "/api/v1/admin/form-schema",
                json={
                    "code": sec_b,
                    "form_family": fam,
                    "family_label": "Dynamic Lifecycle 2026 Form",
                    "part": "Part B",
                    "title": "Research Impact Matrix",
                    "max_marks": 40.0,
                    "order": 2,
                    "fields": [
                        {
                            "id": "tbl_b",
                            "key": "research_matrix",
                            "label": "Research Indicators",
                            "type": "table",
                            "layout": "matrix",
                            "row_header_title": "Indicator",
                            "row_headers": [
                                {"id": "row_scopus", "label": "Scopus Papers"},
                                {"id": "row_patents", "label": "Patents Filed"},
                            ],
                            "columns": [
                                {"id": "col_cnt", "key": "count", "name": "count", "label": "Count", "type": "integer"},
                                {"id": "col_sc", "key": "faculty_score", "name": "faculty_score", "label": "Faculty Score", "type": "number", "max_marks": 40.0},
                            ],
                        }
                    ],
                },
            )
            assert res_b.status_code in (200, 201), res_b.text

            # 2c. Registrar Part
            res_r = await client.post(
                "/api/v1/admin/form-schema",
                json={
                    "code": sec_reg,
                    "form_family": fam,
                    "family_label": "Dynamic Lifecycle 2026 Form",
                    "part": "Part D - Registrar",
                    "title": "Discipline & Conduct",
                    "max_marks": 25.0,
                    "order": 3,
                    "registrar_part": True,
                    "fields": [
                        {"id": "rf1", "key": "conduct_remark", "label": "Conduct Remark", "type": "text", "active": True}
                    ],
                },
            )
            assert res_r.status_code in (200, 201), res_r.text

            # ── Step 3: Assign custom form family to school ──────────────────
            assign_res = await client.put(
                f"/api/v1/admin/schools/{school_code}",
                json={
                    "default_form": fam,
                    "form_variant": fam,
                    "form_type": fam,
                    "form_label": "Dynamic Lifecycle 2026 Form",
                },
            )
            assert assign_res.status_code == 200, assign_res.text

        # ── Step 4: Faculty reads schema (ETag / 304) & submits 2026-2027 ────
        app.dependency_overrides[get_current_user] = lambda: User(
            id="fac-lc-id", email=fac_email, roles=["faculty"], school=school_code, department="Testing"
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            sch_1 = await client.get(f"/api/v1/appraisal/form-schema?form_family={fam}")
            assert sch_1.status_code == 200
            etag_1 = sch_1.headers.get("etag")
            assert etag_1
            codes = [s["code"] for s in sch_1.json()]
            assert sec_a in codes and sec_b in codes and sec_reg in codes

            # Conditional GET -> 304 Not Modified
            sch_304 = await client.get(
                f"/api/v1/appraisal/form-schema?form_family={fam}",
                headers={"If-None-Match": etag_1},
            )
            assert sch_304.status_code == 304

            # Save 2026-2027 dynamic draft
            dyn_form = {
                "form_family": fam,
                sec_a: [{"course_name": "AI Engineering", "faculty_score": 42}],
                sec_b: [
                    {"__rowId": "row_scopus", "count": 2, "faculty_score": 20},
                    {"__rowId": "row_patents", "count": 1, "faculty_score": 10},
                ],
                sec_reg: [{"conduct_remark": "Pending Registrar verification"}],
            }
            draft_res = await client.put(
                "/api/v1/appraisal/snapshot",
                json={
                    "academic_year": "2026-2027",
                    "payload": {"form": dyn_form, "totals": {"partATotal": 42, "partBTotal": 30, "grandTotal": 72}},
                },
            )
            assert draft_res.status_code == 200, draft_res.text

            # Submit 2026-2027 dynamic appraisal
            sub_res = await client.post(
                "/api/v1/appraisal/submit",
                json={
                    "academic_year": "2026-2027",
                    "form_family": fam,
                    "form": dyn_form,
                    "totals": {"partATotal": 42, "partBTotal": 30, "grandTotal": 72},
                },
            )
            assert sub_res.status_code == 200, sub_res.text

            # ── Step 5: Verify 2025-2026 historical data is 100% untouched ───
            snap_old = await client.get("/api/v1/appraisal/snapshot?academic_year=2025-2026")
            assert snap_old.status_code == 200
            old_payload = snap_old.json()["payload"]
            assert old_payload["form"]["lectures"][0]["course"] == "CS101"
            assert old_payload["totals"]["grandTotal"] == 200

            snap_new = await client.get("/api/v1/appraisal/snapshot?academic_year=2026-2027")
            assert snap_new.status_code == 200
            new_payload = snap_new.json()["payload"]
            assert new_payload["form"][sec_a][0]["course_name"] == "AI Engineering"
            assert len(new_payload["form"][sec_b]) == 2

        # Verify CustomSectionRow records persisted cleanly in DB for 2026-2027
        async with AsyncSessionLocal() as db:
            rows_res = await db.execute(
                select(CustomSectionRow).where(
                    CustomSectionRow.faculty_email == fac_email,
                    CustomSectionRow.academic_year == "2026-2027",
                )
            )
            custom_rows = rows_res.scalars().all()
            assert len(custom_rows) >= 3

        # ── Step 6: Full Reviewer Chain (Director -> Dean -> Registrar -> VC) ─
        # 6a. Director review
        app.dependency_overrides[get_current_user] = lambda: User(
            id="dir-lc-id", email="dir_lc@test.com", roles=["director"], school=school_code
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_dir = await client.put(
                f"/api/v1/appraisal-remarks/director/{fac_email}",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 40.0,
                    "part_b_score": 28.0,
                    "remarks": "Director approved custom form",
                    "is_final": True,
                },
            )
            assert r_dir.status_code == 200, r_dir.text

        # 6b. Dean review
        app.dependency_overrides[get_current_user] = lambda: User(
            id="dean-lc-id", email="dean_lc@test.com", roles=["dean"], school="engineering",
            school_tracks={school_code: "engineering"},
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_dean = await client.put(
                f"/api/v1/appraisal-remarks/dean/{fac_email}",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 41.0,
                    "part_b_score": 29.0,
                    "remarks": "Dean approved custom form",
                    "is_final": True,
                },
            )
            assert r_dean.status_code == 200, r_dean.text

        # 6c. Registrar releases Part D with edited dynamic section
        app.dependency_overrides[get_current_user] = lambda: User(
            id="reg-lc-id", email="reg_lc@test.com", roles=["registrar"]
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_reg = await client.post(
                f"/api/v1/dashboard/part-d-release/{fac_email}",
                json={
                    "academic_year": "2026-2027",
                    "registrar_part_d_score": 22.0,
                    "remarks": "Excellent discipline",
                    "sections": {sec_reg: [{"conduct_remark": "Verified Clean"}]},
                },
            )
            assert r_reg.status_code == 200, r_reg.text
            assert r_reg.json()["part_d_status"] == "released"

        # 6d. VC finalizes
        app.dependency_overrides[get_current_user] = lambda: User(
            id="vc-lc-id", email="vc_lc@test.com", roles=["vc"]
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_vc = await client.put(
                f"/api/v1/appraisal-remarks/final/{fac_email}",
                json={
                    "academic_year": "2026-2027",
                    "part_a_score": 41.0,
                    "part_b_score": 29.0,
                    "remarks": "VC Final Approved",
                    "is_final": True,
                },
            )
            assert r_vc.status_code == 200, r_vc.text
            assert r_vc.json()["status"] == "Reviewed"

        # ── Step 7: Schema evolution safety (key lock + ETag rotation + archive) ─
        app.dependency_overrides[get_current_user] = lambda: User(
            id="admin-lc-id", email="admin_lc@test.com", roles=["super_admin"]
        )
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 7a. Renaming an existing field key MUST be rejected (400)
            bad_rename = await client.put(
                f"/api/v1/admin/form-schema/{sec_a}/fields",
                json={
                    "fields": [
                        {
                            "id": "tbl_a",
                            "key": "renamed_key_breaks_history",
                            "label": "Course Delivery Table",
                            "type": "table",
                            "columns": [
                                {"id": "c1", "key": "course_name", "name": "course_name", "label": "Course", "type": "text"},
                            ],
                        }
                    ]
                },
            )
            assert bad_rename.status_code == 400

            # 7b. Additive change (adding a new field) succeeds & rotates ETag
            good_add = await client.put(
                f"/api/v1/admin/form-schema/{sec_a}/fields",
                json={
                    "fields": [
                        {
                            "id": "tbl_a",
                            "key": "course_delivery",
                            "label": "Course Delivery Table",
                            "type": "table",
                            "auto_serial": True,
                            "max_marks": 50.0,
                            "columns": [
                                {"id": "c1", "key": "course_name", "name": "course_name", "label": "Course", "type": "text", "required": True},
                                {"id": "c2", "key": "faculty_score", "name": "faculty_score", "label": "Faculty Score", "type": "number", "max_marks": 50.0},
                                {"id": "c3", "key": "syllabus_pct", "name": "syllabus_pct", "label": "Syllabus %", "type": "number"},
                            ],
                        }
                    ]
                },
            )
            assert good_add.status_code == 200, good_add.text

            sch_2 = await client.get(
                f"/api/v1/appraisal/form-schema?form_family={fam}",
                headers={"If-None-Match": etag_1},
            )
            assert sch_2.status_code == 200
            assert sch_2.headers.get("etag") != etag_1

            # 7c. Archiving the form family preserves all historical 2026-2027 data
            # (First switch school back to standard so archive is allowed)
            await client.put(
                f"/api/v1/admin/schools/{school_code}",
                json={"default_form": "standard", "form_variant": "standard", "form_type": "FORM_A"},
            )
            arch = await client.post(f"/api/v1/admin/form-families/{fam}/archive")
            assert arch.status_code == 200, arch.text

            # Historical 2026-2027 snapshot & declaration are still readable in DB
            fac_detail = await client.get(f"/api/v1/dashboard/faculty/{fac_email}?academic_year=2026-2027")
            assert fac_detail.status_code == 200
            detail_body = fac_detail.json()
            assert detail_body["payload"]["form"][sec_a][0]["course_name"] == "AI Engineering"
            assert detail_body["payload"]["form"][sec_reg][0]["conduct_remark"] == "Verified Clean"
            assert any(r["reviewer_role"] == "vc" for r in detail_body["reviews"])
    finally:
        await _cleanup()
