"""
Comprehensive Functional, Security & Anti-IDOR Tests for Automated Research & Proof
Document Verification + Higher-Authority Flagging (`Faculty_appraisal`):
  1. Regular faculty rejected (403); cross-school Director rejected (403 Anti-IDOR).
  2. Genuine publication + matching DOCX proof + mocked Crossref -> status='verified', confidence >= 90%.
  3. Mismatched / bogus publication + unrelated proof + no registry match -> status='unverified', confidence < 45%.
  4. Patent proof entry verified cleanly against uploaded attachment text (no scholarly registry needed).
  5. Path traversal storage_path (`../../etc/passwd`) safely rejected without reading host files.
  6. Higher authority can flag and clear/resolve flags per document, recording `research_verification_run`,
     `document_flagged`, and `document_flag_resolved` in `activity_logs`.
"""
from io import BytesIO
import os
import sys
import uuid

os.environ["TESTING"] = "True"
os.environ["USE_LOCAL_AUTH"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from docx import Document
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from src.main import app
from src.models.core import ActivityLog, AppraisalDocument, FacultyProfile
from src.models.part_b import JournalPublication, Patent
from src.setup.database import Base, get_db
from src.setup.local_auth import create_access_token
from src.setup.research_verifier import RegistryMatch


def _make_docx(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_automated_research_verification_attachments_flagging_and_anti_idor(tmp_path, monkeypatch):
    db_file = tmp_path / "verification_test.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(uploads_dir))

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    TestSession = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with TestSession() as session:
            yield session

    import src.setup.activity_logger as al
    import src.setup.research_verifier as rv

    orig_session_local = al.AsyncSessionLocal
    al.AsyncSessionLocal = TestSession
    app.dependency_overrides[get_db] = override_get_db

    # Write 3 local proof files inside uploads_dir
    good_docx = uploads_dir / "good_journal.docx"
    good_docx.write_bytes(_make_docx([
        "Deep Learning for Smart Grid Fault Detection",
        "Authors: Dr. Priya Iyer, R. Sharma",
        "Published in IEEE Transactions on Smart Grid (2026)",
        "DOI: 10.1109/TSG.2026.123456 | ISSN: 1949-3053",
    ]))

    bad_docx = uploads_dir / "unrelated_receipt.docx"
    bad_docx.write_bytes(_make_docx([
        "Canteen Lunch Receipt",
        "Item: Veg Thali - Rs 120",
    ]))

    patent_docx = uploads_dir / "patent_cert.docx"
    patent_docx.write_bytes(_make_docx([
        "Patent Grant Certificate - Indian Patent Office",
        "Title: Autonomous Solar Panel Cleaning Robot",
        "Inventor: Priya Iyer",
        "Application / File No: IN202621004567",
    ]))

    # Mock Crossref & OpenAlex (zero live internet dependency in CI)
    async def _fake_crossref(*, doi=None, title=None, author_name=None):
        if doi == "10.1109/TSG.2026.123456" or (title and "smart grid" in title.lower()):
            return RegistryMatch(
                source="crossref",
                title="Deep Learning for Smart Grid Fault Detection",
                authors=["Priya Iyer", "R. Sharma"],
                venue="IEEE Transactions on Smart Grid",
                year=2026,
                doi="10.1109/TSG.2026.123456",
                issn=["1949-3053"],
                publisher="IEEE",
                url="https://doi.org/10.1109/TSG.2026.123456",
                title_similarity=1.0,
                exact_doi=True,
            ), None
        return None, None

    async def _fake_openalex(*, doi=None, title=None):
        return None, None

    monkeypatch.setattr(rv, "lookup_crossref", _fake_crossref)
    monkeypatch.setattr(rv, "lookup_openalex", _fake_openalex)

    try:
        j_good_id = uuid.uuid4()
        j_bad_id = uuid.uuid4()
        p_id = uuid.uuid4()

        async with TestSession() as s:
            s.add_all([
                FacultyProfile(email="priya@example.com", full_name="Dr. Priya Iyer", appraisal_role="faculty", school="SoCSEA", department="CSE", is_active=True),
                FacultyProfile(email="dir.socsea@example.com", full_name="Director SoCSEA", appraisal_role="director", school="SoCSEA", is_active=True),
                FacultyProfile(email="dir.sobb@example.com", full_name="Director SoBB", appraisal_role="director", school="SoBB", is_active=True),
                FacultyProfile(email="vc@example.com", full_name="Vice Chancellor", appraisal_role="vc", is_active=True),
                JournalPublication(
                    id=j_good_id,
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    row_no=0,
                    title="Deep Learning for Smart Grid Fault Detection",
                    journal="IEEE Transactions on Smart Grid",
                    issn="10.1109/TSG.2026.123456",
                    indexing="Scopus",
                    score=25,
                ),
                JournalPublication(
                    id=j_bad_id,
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    row_no=1,
                    title="Quantum Teleportation in Imaginary Networks",
                    journal="Unknown Journal of Everything",
                    issn="0000-0000",
                    indexing="Other",
                    score=20,
                ),
                Patent(
                    id=p_id,
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    row_no=0,
                    title="Autonomous Solar Panel Cleaning Robot",
                    type="Utility",
                    scope="Indian Patent Office",
                    file_no="IN202621004567",
                    score=30,
                ),
                AppraisalDocument(
                    id=uuid.uuid4(),
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    section="journals",
                    row_no=0,
                    doc_key="jour-0",
                    file_name="good_journal.docx",
                    storage_path="good_journal.docx",
                ),
                AppraisalDocument(
                    id=uuid.uuid4(),
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    section="journals",
                    row_no=1,
                    doc_key="jour-1",
                    file_name="unrelated_receipt.docx",
                    storage_path="unrelated_receipt.docx",
                ),
                AppraisalDocument(
                    id=uuid.uuid4(),
                    faculty_email="priya@example.com",
                    academic_year="2026-2027",
                    section="patents",
                    row_no=0,
                    doc_key="pat-0",
                    file_name="patent_cert.docx",
                    storage_path="patent_cert.docx",
                ),
            ])
            await s.commit()

        fac_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'priya@example.com', 'email': 'priya@example.com', 'appraisal_role': 'faculty', 'roles': ['faculty']})}"}
        dir_ok_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'dir.socsea@example.com', 'email': 'dir.socsea@example.com', 'appraisal_role': 'director', 'roles': ['director']})}"}
        dir_bad_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'dir.sobb@example.com', 'email': 'dir.sobb@example.com', 'appraisal_role': 'director', 'roles': ['director']})}"}
        vc_hdr = {"Authorization": f"Bearer {create_access_token({'sub': 'vc@example.com', 'email': 'vc@example.com', 'appraisal_role': 'vc', 'roles': ['vc']})}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Access control: Faculty blocked (403); Cross-school Director blocked (403 Anti-IDOR)
            assert (await ac.get("/api/v1/verification/faculty?faculty_email=priya@example.com&academic_year=2026-2027", headers=fac_hdr)).status_code == 403
            assert (await ac.post("/api/v1/verification/run", headers=fac_hdr, json={"faculty_email": "priya@example.com", "academic_year": "2026-2027", "verify_all": True})).status_code == 403
            assert (await ac.get("/api/v1/verification/faculty?faculty_email=priya@example.com&academic_year=2026-2027", headers=dir_bad_hdr)).status_code == 403

            # 2. SoCSEA Director runs Verify All -> checks BOTH entered data AND attached proofs!
            r_run = await ac.post(
                "/api/v1/verification/run",
                headers=dir_ok_hdr,
                json={"faculty_email": "priya@example.com", "academic_year": "2026-2027", "verify_all": True},
            )
            assert r_run.status_code == 200, r_run.text
            assert "no-store" in r_run.headers.get("cache-control", "").lower()

            body = r_run.json()
            by_key = {it["entry_key"]: it for it in body["items"]}

            good_item = by_key[f"journal:{j_good_id}"]
            assert good_item["status"] == "verified"
            assert good_item["confidence_score"] >= 90
            assert good_item["registry_source"] == "crossref"
            assert good_item["registry_match"]["doi"] == "10.1109/TSG.2026.123456"

            bad_item = by_key[f"journal:{j_bad_id}"]
            assert bad_item["status"] == "unverified"
            assert bad_item["confidence_score"] < 45

            pat_item = by_key[f"patent:{p_id}"]
            assert pat_item["status"] == "verified"
            assert pat_item["confidence_score"] >= 85

            # 3. Path traversal safety check on attachment extraction
            trav = rv.extract_attachment_evidence(
                file_name="passwd.txt",
                storage_path="../../etc/passwd",
                file_url=None,
            )
            assert trav["state"] == "missing"

            # 4. Higher authority (SoCSEA Director) flags the unverified document
            r_flag = await ac.post(
                "/api/v1/verification/flag",
                headers=dir_ok_hdr,
                json={
                    "faculty_email": "priya@example.com",
                    "academic_year": "2026-2027",
                    "entry_type": "journal",
                    "entry_key": f"journal:{j_bad_id}",
                    "flag_reason": "Attachment Mismatch",
                    "flag_note": "Uploaded proof is a canteen receipt instead of a published paper.",
                },
            )
            assert r_flag.status_code == 200, r_flag.text
            assert r_flag.json()["item"]["is_flagged"] is True
            assert r_flag.json()["item"]["flagged_by_role"] == "director"
            assert r_flag.json()["summary"]["flagged_count"] == 1

            # 5. VC can inspect the flag and resolve/clear it cleanly
            r_get = await ac.get("/api/v1/verification/faculty?faculty_email=priya@example.com&academic_year=2026-2027", headers=vc_hdr)
            assert r_get.status_code == 200
            assert r_get.json()["summary"]["flagged_count"] == 1

            r_unflag = await ac.post(
                "/api/v1/verification/unflag",
                headers=vc_hdr,
                json={
                    "faculty_email": "priya@example.com",
                    "academic_year": "2026-2027",
                    "entry_type": "journal",
                    "entry_key": f"journal:{j_bad_id}",
                    "resolution_note": "Faculty removed invalid entry during re-submission.",
                },
            )
            assert r_unflag.status_code == 200, r_unflag.text
            assert r_unflag.json()["summary"]["flagged_count"] == 0

            # 6. Verify permanent audit logs in activity_logs
            async with TestSession() as s:
                logs = (await s.execute(select(ActivityLog))).scalars().all()
                types = {lg.type for lg in logs}
                assert "research_verification_run" in types
                assert "document_flagged" in types
                assert "document_flag_resolved" in types
    finally:
        al.AsyncSessionLocal = orig_session_local
        app.dependency_overrides.clear()
        await engine.dispose()
