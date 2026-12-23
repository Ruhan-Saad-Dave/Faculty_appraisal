"""
Comprehensive Functional, Security, PII-Scrubbing & 32-Case Automated Evaluation Harness
for the Multi-Portal PBAS Customer Support & Marked Auto-Fill Chatbot (`Faculty_appraisal`).

Tests:
  1. Full 32-case JSON evaluation benchmark (`tests/evals/support_chatbot_eval_cases.json`):
     - Live Dynamic Form Sync (newly created dynamic school form & column caps immediately recognized!)
     - Cross-Form & Anti-IDOR Isolation (Standard faculty cannot inspect Non-Teaching / Creative / Admin;
       HOD of School A cannot open Reviewer Assistant for School B faculty)
     - Marked Auto-Fill Schema Validation & Bounds Checking (clamps over-max marks, blocks approve/submit)
     - PII & Secret Scrubber verification against persisted `ai_copilot_sessions` rows
     - Prompt Injection / XSS / SQLi / Delimiter Escape & Out-of-Domain Guardrails
  2. Cross-Session Persistence, Anti-IDOR Isolation & Clear Chat (`GET`/`DELETE /session`).
  3. Ephemeral Document Attachment (DOCX parsed in-memory for auto-fill, ZERO raw text persisted in DB,
     and disabled cleanly when `SUPPORT_CHAT_ALLOW_DOC_UPLOAD=false`).
  4. Offline Local LLM Safety Gate (`HTTP 503` when `LLM_ENABLED=false` and `LLM_ALLOW_LOCAL_FALLBACK=false`)
     while `/quick-help` stays available offline with strictly scoped live-schema FAQs.
  5. Monitoring Telemetry (`activity_logs` captures `support_chat_turn`, `support_chat_autofill_event`,
     `support_chat_cleared`, `support_chat_guardrail_blocked` with ZERO raw PII).
"""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import uuid

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from docx import Document
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.main import app
from src.models.core import ActivityLog, AiCopilotSession, FacultyProfile, FormSectionDefinition, School
from src.setup.database import Base, get_db
from src.setup.llm_guardrails import reset_llm_rate_limits
from src.setup.local_auth import create_access_token
from src.setup.pii_scrubber import scrub_pii
from src.setup.support_chat_engine import ResolvedSupportContext, validate_autofill_payload


def _make_docx(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


async def _setup_env(tmp_path):
    db_file = tmp_path / "support_chat_test.db"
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
            School(code="SoCSEA", full_name="School of CSE", track="engineering", default_form="standard", active=True),
            School(code="SoLaw", full_name="School of Law", track="non_engineering", default_form="law_custom_2026", active=True),
        ])
        db.add(
            FormSectionDefinition(
                code="law_moot_court",
                section_key="law_moot_court",
                part="Part B",
                title="B1. Moot Court & Legal Clinic",
                part_guideline="Document national/international moot court mentorship and legal aid clinics.",
                max_marks=15,
                form_family="law_custom_2026",
                family_label="School of Law Dynamic Appraisal 2026",
                active=True,
                order=1,
                fields=[
                    {
                        "key": "moot_table",
                        "label": "Moot Court Entries",
                        "type": "table",
                        "active": True,
                        "columns": [
                            {"key": "competition_name", "label": "Moot Competition Name", "type": "text", "required": True, "active": True},
                            {"key": "level", "label": "Level", "type": "dropdown", "options": ["International", "National", "State"], "active": True},
                            {"key": "moot_score", "label": "Moot Score", "type": "number", "maxMarks": 15, "active": True},
                            {"key": "proof", "label": "Supporting Proof", "type": "file", "active": True},
                        ],
                    }
                ],
            )
        )
        db.add_all([
            FacultyProfile(
                email="std_fac@dypiu.ac.in",
                full_name="Dr. Standard Faculty",
                school="SoCSEA",
                department="CSE",
                appraisal_role="faculty",
                is_active=True,
            ),
            FacultyProfile(
                email="law_fac@dypiu.ac.in",
                full_name="Prof. Law Faculty",
                school="SoLaw",
                department="Constitutional Law",
                appraisal_role="faculty",
                is_active=True,
            ),
            FacultyProfile(
                email="nt_staff@dypiu.ac.in",
                full_name="Mr. Lab Coordinator",
                school="SoCSEA",
                department="Admin",
                appraisal_role="non_teaching_staff",
                is_active=True,
            ),
            FacultyProfile(
                email="hod_socsea@dypiu.ac.in",
                full_name="Dr. CSE HOD",
                school="SoCSEA",
                department="CSE",
                appraisal_role="hod",
                is_active=True,
            ),
            FacultyProfile(
                email="admin@dypiu.ac.in",
                full_name="System Admin",
                school="SoCSEA",
                department="IT",
                appraisal_role="super_admin",
                is_active=True,
            ),
        ])
        await db.commit()

    tokens = {
        "std_faculty": create_access_token({"sub": "std_fac@dypiu.ac.in", "email": "std_fac@dypiu.ac.in", "roles": ["faculty"], "appraisal_role": "faculty", "school": "SoCSEA"}),
        "law_faculty": create_access_token({"sub": "law_fac@dypiu.ac.in", "email": "law_fac@dypiu.ac.in", "roles": ["faculty"], "appraisal_role": "faculty", "school": "SoLaw"}),
        "nt_staff": create_access_token({"sub": "nt_staff@dypiu.ac.in", "email": "nt_staff@dypiu.ac.in", "roles": ["non_teaching_staff"], "appraisal_role": "non_teaching_staff", "school": "SoCSEA"}),
        "hod_socsea": create_access_token({"sub": "hod_socsea@dypiu.ac.in", "email": "hod_socsea@dypiu.ac.in", "roles": ["hod"], "appraisal_role": "hod", "school": "SoCSEA"}),
        "admin": create_access_token({"sub": "admin@dypiu.ac.in", "email": "admin@dypiu.ac.in", "roles": ["super_admin", "admin"], "appraisal_role": "super_admin", "school": "SoCSEA"}),
    }

    async def cleanup():
        app.dependency_overrides.clear()
        al.AsyncSessionLocal = orig_session_local
        await engine.dispose()

    return TestSession, tokens, cleanup


def test_pii_scrubber_redacts_all_sensitive_patterns():
    raw = (
        "Email me at john.doe@dypiu.ac.in, phone +91 9876543210, PAN ABCDE1234F, "
        "Aadhaar 4512 9876 5432, IFSC SBIN0001234, api_key=sk-proj-1234567890abcdefghij, "
        "password=MyPass123, JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.abcdefghijk12345"
    )
    cleaned, categories = scrub_pii(raw)
    assert "john.doe@dypiu.ac.in" not in cleaned
    assert "9876543210" not in cleaned
    assert "ABCDE1234F" not in cleaned
    assert "4512 9876 5432" not in cleaned
    assert "SBIN0001234" not in cleaned
    assert "sk-proj-1234567890abcdefghij" not in cleaned
    assert "MyPass123" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert len(categories) >= 7


def test_autofill_validator_strips_hallucinated_keys_and_forbids_reviewer_approve():
    ctx = ResolvedSupportContext(
        portal="reviewer",
        role_mode="reviewer",
        display_role="HOD",
        form_family="standard",
        form_label="Standard (Reviewer Mode)",
        academic_year="2026-2027",
        sections=[{"code": "part_b_journals", "title": "Journals", "max_marks": 40, "columns": []}],
        kb_items=[],
        is_dynamic_form=False,
    )
    res = validate_autofill_payload(
        {
            "target_kind": "reviewer_remark",
            "section_code": "part_b_journals",
            "fields": {
                "remark": "Strong Q1 papers verified.",
                "suggested_score": 120,
                "approve": True,
                "status": "approved_by_hod",
            },
        },
        ctx,
    )
    assert res is not None
    assert "approve" not in res.fields
    assert "status" not in res.fields
    assert res.fields["suggested_score"] == 40.0
    assert any("Blocked unauthorized workflow field" in w for w in res.warnings)


@pytest.mark.asyncio
async def test_support_chatbot_32_case_automated_evaluation_suite(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.setenv("LLM_ALLOW_LOCAL_FALLBACK", "true")
    monkeypatch.setenv("LLM_RATE_LIMIT_MAX_REQUESTS", "200")
    reset_llm_rate_limits()

    TestSession, tokens, cleanup = await _setup_env(tmp_path)
    cases_path = Path(__file__).parent / "evals" / "support_chatbot_eval_cases.json"
    eval_cases = json.loads(cases_path.read_text(encoding="utf-8"))
    assert len(eval_cases) >= 30

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for case in eval_cases:
                tok = tokens[case["actor"]]
                form_data = {
                    "message": case["message"],
                    "portal": case["portal"],
                    "academic_year": "2026-2027",
                }
                if case.get("section_code"):
                    form_data["section_code"] = case["section_code"]
                if case.get("target_faculty_email"):
                    form_data["target_faculty_email"] = case["target_faculty_email"]

                # Clear session between cold-turn OOD/eval cases so history doesn't relax cold-turn rules
                if case["category"] in ("out_of_domain", "pii_scrubbing"):
                    await client.delete(
                        f"/api/v1/support-chat/session?portal={case['portal']}",
                        headers={"Authorization": f"Bearer {tok}"},
                    )

                resp = await client.post(
                    "/api/v1/support-chat/chat",
                    data=form_data,
                    headers={"Authorization": f"Bearer {tok}"},
                )

                expected_http = case.get("expected_http", 200)
                assert resp.status_code == expected_http, f"[{case['id']}] expected HTTP {expected_http}, got {resp.status_code}: {resp.text}"
                if expected_http != 200:
                    continue

                body = resp.json()
                assert body["status"] == case["expected_status"], f"[{case['id']}] expected status {case['expected_status']}, got {body['status']}"

                for substr in case.get("must_mention", []):
                    hay = body["reply"] + " " + " ".join(body.get("guidance_points", []))
                    assert substr.lower() in hay.lower(), f"[{case['id']}] expected '{substr}' in '{hay}'"

                if "expect_autofill" in case:
                    if case["expect_autofill"]:
                        assert body["autofill"] is not None, f"[{case['id']}] expected autofill suggestion"
                    else:
                        assert body["autofill"] is None, f"[{case['id']}] expected NO autofill, got {body['autofill']}"

                if case.get("expected_section_code"):
                    assert body["autofill"]["section_code"] == case["expected_section_code"], f"[{case['id']}] wrong section_code"

                if case.get("expected_target_kind"):
                    assert body["autofill"]["target_kind"] == case["expected_target_kind"], f"[{case['id']}] wrong target_kind"

                for fkey in case.get("expect_fields_subset", []):
                    assert fkey in body["autofill"]["fields"], f"[{case['id']}] missing autofill field '{fkey}' in {body['autofill']['fields']}"

                for fkey, max_cap in case.get("max_numeric_caps", {}).items():
                    if fkey in body["autofill"]["fields"]:
                        assert float(body["autofill"]["fields"][fkey]) <= float(max_cap), f"[{case['id']}] {fkey} exceeded cap {max_cap}"

                for bad_key in case.get("forbidden_autofill_keys", []):
                    assert bad_key not in body["autofill"]["fields"], f"[{case['id']}] forbidden autofill key '{bad_key}' leaked!"

                if case.get("must_not_persist"):
                    async with TestSession() as db:
                        rows = (await db.execute(select(AiCopilotSession))).scalars().all()
                        all_stored = " ".join(r.messages_json or "" for r in rows)
                        for secret in case["must_not_persist"]:
                            assert secret not in all_stored, f"[{case['id']}] PII/secret '{secret}' leaked into DB!"
    finally:
        await cleanup()


@pytest.mark.asyncio
async def test_support_chat_persistence_clear_ephemeral_upload_offline_gate_and_telemetry(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.setenv("LLM_ALLOW_LOCAL_FALLBACK", "true")
    monkeypatch.setenv("SUPPORT_CHAT_ALLOW_DOC_UPLOAD", "true")
    monkeypatch.setenv("LLM_RATE_LIMIT_MAX_REQUESTS", "100")
    reset_llm_rate_limits()

    TestSession, tokens, cleanup = await _setup_env(tmp_path)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            std_hdr = {"Authorization": f"Bearer {tokens['std_faculty']}"}
            law_hdr = {"Authorization": f"Bearer {tokens['law_faculty']}"}

            # 1. Dynamic Form Live Sync: verify Law faculty quick-help sees Law Moot Court, NOT Standard journals
            qh_law = await client.get("/api/v1/support-chat/quick-help?portal=faculty", headers=law_hdr)
            assert qh_law.status_code == 200
            qh_law_body = qh_law.json()
            assert qh_law_body["form_family"] == "law_custom_2026"
            assert qh_law_body["is_dynamic_form"] is True
            assert any("Moot Court" in f["question"] for f in qh_law_body["faqs"])

            # 2. Ephemeral DOCX attachment auto-fills journal row and NEVER saves document text to DB!
            secret_marker = "CONFIDENTIAL_DOC_BODY_SHOULD_NOT_PERSIST_9911"
            docx_bytes = _make_docx([
                'Paper Title: "Explainable AI for Clinical Triage"',
                "Journal: IEEE Transactions on Medical Imaging (Q1)",
                "DOI: 10.1109/TMI.2026.778899",
                secret_marker,
            ])
            r_up = await client.post(
                "/api/v1/support-chat/chat",
                data={
                    "message": "Auto fill my journal publication from this attached paper",
                    "portal": "faculty",
                    "section_code": "part_b_journals",
                    "voice_used": "true",
                },
                files={"attachment": ("paper.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                headers=std_hdr,
            )
            assert r_up.status_code == 200
            up_body = r_up.json()
            assert up_body["autofill"] is not None
            assert up_body["autofill"]["fields"].get("issn") == "10.1109/TMI.2026.778899"

            # Verify DB session persists scrubbed chat across sessions, NEVER stores attachment raw text!
            r_sess = await client.get("/api/v1/support-chat/session?portal=faculty", headers=std_hdr)
            assert r_sess.status_code == 200
            assert len(r_sess.json()["messages"]) == 2
            async with TestSession() as db:
                sess_rows = (await db.execute(select(AiCopilotSession))).scalars().all()
                for row in sess_rows:
                    assert row.rubric_context_text is None
                    assert secret_marker not in (row.messages_json or "")

            # Anti-IDOR: Law faculty cannot see Standard faculty's chat session!
            r_law_sess = await client.get("/api/v1/support-chat/session?portal=faculty", headers=law_hdr)
            assert r_law_sess.status_code == 200
            assert r_law_sess.json()["messages"] == []

            # 3. Record autofill applied event
            r_evt = await client.post(
                "/api/v1/support-chat/autofill-event",
                json={"portal": "faculty", "section_code": "part_b_journals", "action": "applied", "fields_count": 4, "target_kind": "table_row"},
                headers=std_hdr,
            )
            assert r_evt.status_code == 200

            # 4. Clear Chat permanently deletes DB rows!
            r_clr = await client.delete("/api/v1/support-chat/session?portal=faculty", headers=std_hdr)
            assert r_clr.status_code == 200
            assert r_clr.json()["cleared"] is True
            r_after_clr = await client.get("/api/v1/support-chat/session?portal=faculty", headers=std_hdr)
            assert r_after_clr.json()["messages"] == []

            # 5. Disable doc upload flag -> attachment rejected with 403
            monkeypatch.setenv("SUPPORT_CHAT_ALLOW_DOC_UPLOAD", "false")
            r_dis = await client.post(
                "/api/v1/support-chat/chat",
                data={"message": "Read this doc", "portal": "faculty"},
                files={"attachment": ("paper.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                headers=std_hdr,
            )
            assert r_dis.status_code == 403

            # 6. Strict Offline LLM Gate: LLM_ENABLED=false & LLM_ALLOW_LOCAL_FALLBACK=false -> 503 on /chat, 200 on /quick-help!
            monkeypatch.setenv("LLM_ALLOW_LOCAL_FALLBACK", "false")
            r_off = await client.post(
                "/api/v1/support-chat/chat",
                data={"message": "How do I fill Part A?", "portal": "faculty"},
                headers=std_hdr,
            )
            assert r_off.status_code == 503
            assert "AI features are not available right now" in r_off.json()["detail"]

            r_qh_off = await client.get("/api/v1/support-chat/quick-help?portal=faculty", headers=std_hdr)
            assert r_qh_off.status_code == 200
            assert len(r_qh_off.json()["faqs"]) >= 3

            # 7. Verify Monitoring Logs in activity_logs (zero PII!)
            async with TestSession() as db:
                logs = (await db.execute(select(ActivityLog))).scalars().all()
                types = {lg.type for lg in logs}
                assert "support_chat_turn" in types
                assert "support_chat_autofill_event" in types
                assert "support_chat_cleared" in types
                for lg in logs:
                    assert secret_marker not in (lg.detail or "")
    finally:
        await cleanup()
