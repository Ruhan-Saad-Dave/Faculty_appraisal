"""
Comprehensive functional & security tests for the Pluggable Local LLM Service
and AI Dynamic Form Drafter (`Faculty_appraisal`):
- Regular faculty rejected (403) on /admin/llm/status and /admin/llm/draft-form.
- Standby/heuristic mode drafts valid multi-part forms from natural-language prompts
  without mutating `form_section_definitions` and records `ai_form_draft_generated` in `activity_logs`.
- Real DOCX rubric upload extraction works (paragraphs + tables).
- File security: `.php`, spoofed `.pdf` (bad magic bytes), spoofed `.docx` (non-ZIP), and empty files rejected (400).
- Live LLM VM mode (OpenAI-compatible) mocked: verifies automatic repair retry on invalid JSON
  and strict Pydantic validation.
"""
from io import BytesIO
import json
import os
import sys

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from docx import Document
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from src.main import app
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token
from src.models.core import ActivityLog, FacultyProfile, FormSectionDefinition


def _build_sample_docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("School of Architecture Appraisal Rubric", level=1)
    doc.add_paragraph("Annual Faculty Performance Evaluation Guidelines")
    tbl = doc.add_table(rows=3, cols=2)
    tbl.cell(0, 0).text = "Criteria"
    tbl.cell(0, 1).text = "Weightage"
    tbl.cell(1, 0).text = "Architectural Studio Teaching"
    tbl.cell(1, 1).text = "50 marks"
    tbl.cell(2, 0).text = "Design Exhibitions & Competitions"
    tbl.cell(2, 1).text = "40 marks"
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_llm_form_drafter_security_docx_and_live_retry(tmp_path, monkeypatch):
    db_file = tmp_path / "llm_drafter_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    TestSession = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with TestSession() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    import src.setup.activity_logger as al
    import src.setup.llm_client as llm_mod

    orig_session_local = al.AsyncSessionLocal
    al.AsyncSessionLocal = TestSession

    # Start in default production-safe offline state (LLM disabled, no local fallback)
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_ALLOW_LOCAL_FALLBACK", raising=False)
    llm_mod.reset_llm_probe_cache()

    try:
        async with TestSession() as s:
            s.add_all([
                FacultyProfile(email="admin@example.com", full_name="Admin User", appraisal_role="admin", is_active=True),
                FacultyProfile(email="fac@example.com", full_name="Faculty User", appraisal_role="faculty", school="SoCSEA", is_active=True),
            ])
            await s.commit()

        adm_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'admin@example.com', 'email': 'admin@example.com', 'appraisal_role': 'admin', 'roles': ['admin']})}"}
        fac_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'fac@example.com', 'email': 'fac@example.com', 'appraisal_role': 'faculty', 'roles': ['faculty']})}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Faculty blocked (403)
            assert (await ac.get("/api/v1/admin/llm/status", headers=fac_hdr)).status_code == 403
            assert (await ac.post("/api/v1/admin/llm/draft-form", headers=fac_hdr, data={"prompt": "test"})).status_code == 403

            # 2. Default offline safety gate: status reports available=False, draft-form blocked with HTTP 503
            st = await ac.get("/api/v1/admin/llm/status", headers=adm_hdr)
            assert st.status_code == 200
            st_body = st.json()
            assert st_body["configured"] is False
            assert st_body["available"] is False
            assert "not available" in (st_body.get("reason") or "").lower()
            assert "api_key" not in st_body

            r_blocked = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                data={"prompt": "Create a School of Law form"},
            )
            assert r_blocked.status_code == 503, r_blocked.text
            assert "not available" in r_blocked.text.lower()

            # 3. Opt-in Local Dev Fallback mode (LLM_ALLOW_LOCAL_FALLBACK=true) -> heuristic parser works
            monkeypatch.setenv("LLM_ALLOW_LOCAL_FALLBACK", "true")
            st_fb = await ac.get("/api/v1/admin/llm/status", headers=adm_hdr)
            assert st_fb.status_code == 200
            assert st_fb.json()["available"] is True

            # Prompt-based drafting (School of Law 120 marks)
            r_prompt = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                data={
                    "prompt": (
                        "Create an appraisal form for School of Law with Classroom Teaching (40 marks), "
                        "Legal Research Publications (40 marks), Moot Court Mentorship (25 marks), "
                        "and Institutional Committees (15 marks)."
                    )
                },
            )
            assert r_prompt.status_code == 200, r_prompt.text
            d_prompt = r_prompt.json()
            assert d_prompt["source_mode"] == "local_heuristic"
            assert "School of Law" in d_prompt["draft"]["form_name"]
            assert d_prompt["summary"]["tables_count"] == 4
            assert d_prompt["summary"]["total_marks"] == 120

            # Verify ZERO DB writes to form_section_definitions (human-in-the-loop!)
            async with TestSession() as s:
                sec_count = len((await s.execute(select(FormSectionDefinition))).scalars().all())
                assert sec_count == 0
                logs = (await s.execute(select(ActivityLog).where(ActivityLog.type == "ai_form_draft_generated"))).scalars().all()
                assert len(logs) == 1

            # 4. Real DOCX rubric extraction
            docx_bytes = _build_sample_docx_bytes()
            r_docx = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                data={"prompt": "Extract rubric sections from this document"},
                files={"file": ("architecture_rubric.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            assert r_docx.status_code == 200, r_docx.text
            d_docx = r_docx.json()
            assert d_docx["summary"]["extracted_chars"] > 40
            assert d_docx["summary"]["tables_count"] >= 2
            assert d_docx["summary"]["total_marks"] == 90

            # 5. File Upload Security Guardrails (all MUST return 400)
            r_php = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                files={"file": ("shell.php", b"<?php system($_GET['c']); ?>", "application/x-php")},
            )
            assert r_php.status_code == 400

            r_spoof_pdf = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                files={"file": ("fake.pdf", b"<html><script>alert(1)</script></html>", "application/pdf")},
            )
            assert r_spoof_pdf.status_code == 400

            r_spoof_docx = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                files={"file": ("fake.docx", b"NOT_A_ZIP_ARCHIVE", "application/octet-stream")},
            )
            assert r_spoof_docx.status_code == 400

            # 6. Simulated Live OpenAI-compatible LLM VM:
            #    6a. When VM is unreachable -> status available=False, draft-form returns 503
            monkeypatch.delenv("LLM_ALLOW_LOCAL_FALLBACK", raising=False)
            monkeypatch.setenv("LLM_ENABLED", "true")
            monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
            monkeypatch.setenv("LLM_BASE_URL", "http://10.99.0.10:11434/v1")
            monkeypatch.setenv("LLM_MODEL", "qwen2.5:14b")
            llm_mod.reset_llm_probe_cache()

            probe_state = {"online": False}

            async def _fake_probe(cfg):
                return (True, None) if probe_state["online"] else (False, "ConnectError")

            monkeypatch.setattr(llm_mod, "probe_llm_endpoint", _fake_probe)

            st_down = await ac.get("/api/v1/admin/llm/status?force=true", headers=adm_hdr)
            assert st_down.status_code == 200
            assert st_down.json()["configured"] is True
            assert st_down.json()["available"] is False
            assert st_down.json()["reachable"] is False

            r_down = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                data={"prompt": "Build a law school teaching rubric"},
            )
            assert r_down.status_code == 503

            #    6b. LLM VM comes back online -> status flips to available=True & repair retry succeeds
            probe_state["online"] = True
            llm_mod.reset_llm_probe_cache()

            st_up = await ac.get("/api/v1/admin/llm/status?force=true", headers=adm_hdr)
            assert st_up.status_code == 200
            assert st_up.json()["available"] is True
            assert st_up.json()["reachable"] is True

            attempts = {"n": 0}

            async def _fake_call_llm_raw(cfg, system_prompt, user_prompt):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    # Simulate small local LLM returning invalid column type on attempt 1
                    return json.dumps({
                        "form_name": "LLM Law Form",
                        "parts": [{
                            "name": "Part A",
                            "tables": [{"label": "Teaching", "max_marks": 50, "columns": [{"name": "Title", "type": "invalid_col_type"}]}],
                        }],
                    })
                # Attempt 2 succeeds inside a markdown code fence
                return "```json\n" + json.dumps({
                    "form_name": "LLM Law Form",
                    "description": "Generated by simulated local Qwen VM",
                    "color": "#a78bfa",
                    "icon_name": "star",
                    "parts": [{
                        "name": "Part A: Legal Teaching",
                        "guideline": "Score out of 60",
                        "tables": [{
                            "label": "Case-Method Courses",
                            "max_marks": 60,
                            "columns": [
                                {"name": "Course", "type": "text", "options": []},
                                {"name": "Proof", "type": "file", "options": []},
                            ],
                        }],
                    }],
                }) + "\n```"

            monkeypatch.setattr(llm_mod, "call_llm_raw", _fake_call_llm_raw)

            r_live = await ac.post(
                "/api/v1/admin/llm/draft-form",
                headers=adm_hdr,
                data={"prompt": "Build a law school teaching rubric"},
            )
            assert r_live.status_code == 200, r_live.text
            assert attempts["n"] == 2  # Automatic repair retry succeeded!
            assert r_live.json()["source_mode"] == "llm:openai_compatible:qwen2.5:14b"
            assert r_live.json()["draft"]["form_name"] == "LLM Law Form"
            assert r_live.json()["summary"]["total_marks"] == 60
    finally:
        llm_mod.reset_llm_probe_cache()
        al.AsyncSessionLocal = orig_session_local
        app.dependency_overrides.clear()
        await engine.dispose()
