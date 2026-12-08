"""
Seeds a 100% synthetic/dummy SQLite database (scripts/local_demo/demo.db) for localhost PBAS demos.
Contains ZERO real user data, emails, phone numbers, or production records.

Populates:
  - All 10 official DYPIU schools (Standard, Media Communication, Design Arts, CISR)
  - 2 Academic Years:
      * 2025-2026 (Past Year - Closed, all appraisals completed & finalized for historical reports/charts)
      * 2026-2027 (Current Year - Open, appraisals across EVERY workflow stage for live demoing)
  - 25 synthetic accounts covering all 10 roles (Password for all: Demo@1234)
  - Realistic Part A, Part B, Part C, Part D (Registrar), Non-Teaching Staff appraisals
  - Dummy PDF proof documents in scripts/local_demo/uploads/
  - Announcements, Feedback tickets, Activity Logs, and Non-Teaching workflow templates

Re-run anytime to cleanly reset the demo database to its fresh initial state.
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
BACKEND_DIR = DEMO_DIR.parents[1]
DB_PATH = (DEMO_DIR / "demo.db").resolve()
UPLOADS_DIR = (DEMO_DIR / "uploads").resolve()

# Remove existing demo DB for clean deterministic reset
if DB_PATH.exists():
    DB_PATH.unlink()
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{DB_PATH.as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["USE_LOCAL_AUTH"] = "true"
os.environ["TWO_FACTOR_AUTH"] = "false"
os.environ["MFA_ENABLED"] = "false"
os.environ["JWT_SECRET_KEY"] = "local-demo-jwt-secret-key-not-for-production-2026"
os.environ["USE_LOCAL_STORAGE"] = "true"
os.environ["LOCAL_STORAGE_DIR"] = str(UPLOADS_DIR)
os.environ["APP_URL"] = "http://localhost:8000"
os.environ["SKIP_AUTO_MIGRATIONS"] = "true"

from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB

@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "TEXT"

sys.path.insert(0, str(BACKEND_DIR))

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

import src.models
from src.setup.database import Base, engine, AsyncSessionLocal
from src.setup.local_auth import get_password_hash
from src.models.core import (
    School,
    Department,
    FacultyProfile,
    AppraisalConfig,
    ModuleConfig,
    Announcement,
    Feedback,
    ActivityLog,
    Declaration,
    AppraisalSnapshot,
    AppraisalReview,
    ReviewerSnapshot,
    AppraisalDocument,
    RoleAssignment,
)
from src.models.non_teaching import (
    NonTeachingAppraisal,
    NonTeachingPartAItem,
    NonTeachingPartBRating,
    NTDesignation,
    NTWorkflowTemplate,
    NTWorkflowTemplateStep,
    NTWorkflowAssignment,
    NTWorkflowInstance,
    NTWorkflowInstanceStep,
)
from src.models import part_a as ma
from src.models import part_b as mb

DEMO_PASSWORD = "Demo@1234"
PAST_YEAR = "2025-2026"
CURR_YEAR = "2026-2027"
NOW = datetime.now(timezone.utc)


def create_dummy_pdf(rel_path: str, title: str, subtitle: str) -> str:
    """Generates a tiny valid PDF proof document under scripts/local_demo/uploads/."""
    full_path = UPLOADS_DIR / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(full_path), pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 760, "DYPIU PBAS — Sample Supporting Proof (Demo)")
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 720, title)
    c.setFont("Helvetica", 11)
    c.drawString(72, 695, subtitle)
    c.setFont("Helvetica-Oblique", 10)
    c.drawString(72, 650, "Synthetic placeholder document generated strictly for localhost demonstration.")
    c.drawString(72, 635, "Contains no real faculty, institutional, or personal information.")
    c.save()
    return f"/api/v1/upload/view/{rel_path.replace(os.sep, '/')}"


def build_standard_form_payload(
    profile: dict,
    year: str,
    seed_offset: int = 0,
    proof_urls: dict | None = None,
    reviewer_scores: dict | None = None,
) -> tuple[dict, dict]:
    """Builds a rich, realistic Standard/Creative appraisal snapshot payload and totals."""
    proof_urls = proof_urls or {}
    rv = reviewer_scores or {}
    is_past = (year == PAST_YEAR)
    s_bump = -2 if is_past else 0

    def r_vals(self_score: float):
        d = {"score": str(self_score)}
        for role, mult in rv.items():
            d[role] = str(round(self_score * mult, 1))
        return d

    lec1_score = max(14, 19 + s_bump - (seed_offset % 3))
    lec2_score = max(13, 18 + s_bump - ((seed_offset + 1) % 3))
    cf_score = max(12, 16 + s_bump)
    innov_score = max(10, 14 + s_bump)
    proj_score = max(10, 13 + s_bump)
    fb_score = max(15, 18 + s_bump)
    dept_score = max(8, 12 + s_bump)
    uni_score = max(7, 10 + s_bump)
    evt_score = max(7, 10 + s_bump)
    soc_score = max(6, 8 + s_bump)
    ind_score = max(7, 10 + s_bump)
    alu_score = max(5, 8 + s_bump)
    plc_score = max(6, 9 + s_bump)
    acr_score = max(7, 9 + s_bump)

    part_a_total = min(
        180,
        round((lec1_score + lec2_score) / 2 + cf_score + innov_score + proj_score + fb_score
              + dept_score + uni_score + evt_score + soc_score + ind_score + alu_score + plc_score + acr_score, 1)
    )

    j1_score = max(18, 25 + s_bump)
    j2_score = max(14, 18 + s_bump)
    book_score = max(10, 15 + s_bump)
    conf_score = max(10, 14 + s_bump)
    pat_score = max(10, 15 + s_bump) if seed_offset % 2 == 0 else 0
    fdp_score = max(8, 12 + s_bump)
    prop_score = max(10, 14 + s_bump)
    part_b_total = min(150, round(j1_score + j2_score + book_score + conf_score + pat_score + fdp_score + prop_score, 1))

    part_c_total = round(16 + (seed_offset % 4) + (0 if is_past else 1), 1)
    part_d_total = 18.0 if rv.get("registrar") else 0.0
    grand_total = round(part_a_total + part_b_total + part_c_total + part_d_total, 1)

    sem_odd = f"Odd {year[:4]}"
    sem_even = f"Even {year[5:]}"

    form = {
        "info": {
            "name": profile["full_name"],
            "email": profile["email"],
            "employeeId": profile["employee_id"],
            "designation": profile["designation"],
            "qualification": profile["qualification"],
            "department": profile["department"],
            "school": profile["school"],
            "experience": profile["teaching_experience"],
            "academicYear": year,
        },
        "lectures": [
            {
                "semester": sem_odd,
                "courseCode": f"CS{301 + seed_offset}",
                "courseName": "Distributed Systems & Cloud Computing" if profile["school"] == "SoCSEA" else f"Core Studio / Course {seed_offset + 1}",
                "planned": "42",
                "conducted": "41",
                "max": 20,
                **r_vals(lec1_score),
            },
            {
                "semester": sem_even,
                "courseCode": f"CS{402 + seed_offset}",
                "courseName": "Software Engineering & Quality Assurance" if profile["school"] == "SoCSEA" else f"Applied Lab / Workshop {seed_offset + 2}",
                "planned": "40",
                "conducted": "39",
                "max": 20,
                **r_vals(lec2_score),
            },
        ],
        "courseFile": [
            {
                "course": f"CS{301 + seed_offset}",
                "title": "Complete Course File with CO-PO Attainment & Rubrics",
                "details": "Course Plan, Assessment Rubrics, Question Bank, CO-PO Mapping",
                "max": 20,
                **r_vals(cf_score),
            }
        ],
        "innovRows": [
            {
                "method": "Project-Based Learning",
                "details": "Implemented semester-long industry capstone studio with Git CI checks",
                "max": 10,
                **r_vals(min(10, innov_score)),
            },
            {
                "method": "Flip classroom (with proof of material shared)",
                "details": "Pre-recorded lecture micro-modules shared on LMS before lab sessions",
                "max": 10,
                **r_vals(max(4, innov_score - 8)),
            },
        ],
        "projects": [
            {
                "label": "B.Tech / Undergraduate Capstone Projects Guided (3 Groups)",
                "max": 15,
                **r_vals(proj_score),
            }
        ],
        "feedback": [
            {
                "courseCode": f"CS{301 + seed_offset}",
                "feedback1": "4.6",
                "feedback2": "4.7",
                "max": 20,
                **r_vals(fb_score),
            }
        ],
        "deptActs": [
            {
                "activity": "NBA / NAAC Criteria Coordinator & Timetable Committee Member",
                "nature": "Departmental Quality Assurance",
                "max": 15,
                **r_vals(dept_score),
            }
        ],
        "uniActs": [
            {
                "activity": "University Examination Moderation & Curriculum Review Board",
                "nature": "Institutional Committee",
                "max": 15,
                **r_vals(uni_score),
            }
        ],
        "eventRows": [
            {
                "event": f"Annual Tech & Innovation Symposium ({year})",
                "role": "Convener",
                "date": f"15/11/{year[:4]}",
                "level": "National",
                "max": 15,
                **r_vals(evt_score),
            }
        ],
        "society": [
            {
                "activity": "Rural Digital Literacy & STEM Mentorship Camp",
                "status": "Completed",
                "details": "Conducted weekend hands-on coding & cybersecurity awareness workshop",
                "max": 10,
                **r_vals(soc_score),
            }
        ],
        "industry": [
            {
                "name": "Apex Cloud Technologies Pvt. Ltd.",
                "details": "MoU coordination, guest lecture series, and live internship evaluation",
                "max": 15,
                **r_vals(ind_score),
            }
        ],
        "alumniRows": [
            {
                "activity": "Alumni Career Mentorship & Mock Technical Interviews",
                "details": "Connected 12 alumni engineers with final-year students",
                "date": f"20/01/{year[5:]}",
                "max": 10,
                **r_vals(alu_score),
            }
        ],
        "placementRows": [
            {
                "type": "Placement Readiness Bootcamp",
                "name": "System Design & DSA Interview Prep Cohort",
                "date": f"10/02/{year[5:]}",
                "max": 10,
                **r_vals(plc_score),
            }
        ],
        "acr": [
            {
                "label": "Punctuality, Academic Discipline & Institutional Initiative",
                "max": 10,
                **r_vals(acr_score),
            }
        ],
        "journals": [
            {
                "title": f"Adaptive Outcome-Based Assessment Analytics Using Async Microservices ({year})",
                "journal": "IEEE Access (SCIE / Q1 Indexed)",
                "issn": "2169-3536",
                "impactFactor": "3.9",
                "indexed": "SCIE / Scopus",
                "role": "First Author",
                "max": 30,
                **r_vals(j1_score),
            },
            {
                "title": f"Role-Based Workflow Optimization for Higher Education Quality Assurance ({year})",
                "journal": "International Journal of Educational Technology",
                "issn": "2365-9440",
                "impactFactor": "2.4",
                "indexed": "Scopus",
                "role": "Co-Author",
                "max": 25,
                **r_vals(j2_score),
            },
        ],
        "books": [
            {
                "title": "Modern Distributed Web Architectures: Design Patterns & Case Studies",
                "book": "Springer Lecture Notes in Networks and Systems",
                "isbn": "978-3-031-00001-9",
                "publisher": "Springer Nature",
                "firstAuthor": profile["full_name"],
                "max": 20,
                **r_vals(book_score),
            }
        ],
        "confs": [
            {
                "title": f"Automated RBAC Auditing in University ERP Platforms ({year})",
                "type": "Paper Presentation",
                "organization": "IEEE International Conference on Computing & Education",
                "level": "International",
                "max": 15,
                **r_vals(conf_score),
            }
        ],
        "patents": (
            [
                {
                    "title": "Dynamic Multi-Tier Academic Appraisal Schema Versioning Engine",
                    "type": "Utility Patent",
                    "scope": "National (Indian Patent Office)",
                    "status": "Published",
                    "fileNo": f"20262100{1040 + seed_offset}",
                    "max": 20,
                    **r_vals(pat_score),
                }
            ]
            if pat_score > 0
            else []
        ),
        "fdps": [
            {
                "program": "1-Week AICTE-ATAL FDP on Generative AI & Outcome-Based Education",
                "duration": "6 Days",
                "organization": "IIT Bombay / AICTE ATAL Academy",
                "max": 15,
                **r_vals(fdp_score),
            }
        ],
        "proposals": [
            {
                "title": "AI-Assisted Curriculum Outcome Attainment Analytics",
                "duration": "24 Months",
                "agency": "DST / ANRF Research Grant",
                "amount": "1850000",
                "max": 15,
                **r_vals(prop_score),
            }
        ],
        "summaryOtherInfo": (
            f"Consistent academic delivery, research publications, and institutional quality contributions during {year}."
        ),
    }

    docs = {}
    if proof_urls.get("journal"):
        docs["journals-0"] = [{"url": proof_urls["journal"], "name": "Journal_Publication_Proof.pdf", "type": "application/pdf"}]
    if proof_urls.get("fdp"):
        docs["fdps-0"] = [{"url": proof_urls["fdp"], "name": "FDP_Certificate.pdf", "type": "application/pdf"}]
    if proof_urls.get("course"):
        docs["courseFile-0"] = [{"url": proof_urls["course"], "name": "Course_File_Verification.pdf", "type": "application/pdf"}]

    totals = {
        "partATotal": part_a_total,
        "partBTotal": part_b_total,
        "partCTotal": part_c_total,
        "partDTotal": part_d_total,
        "grandTotal": grand_total,
    }
    payload = {
        "form": form,
        "docs": docs,
        "totals": totals,
        "academicYear": year,
        "meta": {"seeded": True, "demo": True, "academicYear": year},
    }
    return payload, totals


def build_nt_payload(profile: dict, year: str, self_total: float, ro_total: float = 0, reg_total: float = 0, vc_total: float = 0) -> dict:
    return {
        "staffInfo": {
            "name": profile["full_name"],
            "email": profile["email"],
            "employeeId": profile["employee_id"],
            "designation": profile["designation"],
            "department": profile["department"],
            "academicYear": year,
        },
        "partA": [
            {
                "key": "core_duties",
                "title": "Execution of Core Departmental Responsibilities & SLA Compliance",
                "maxMarks": 30,
                "details": f"Maintained 99.4% ticket resolution SLA and zero audit non-conformities during {year}.",
                "selfMarks": round(self_total * 0.45, 1),
                "roMarks": round(ro_total * 0.45, 1) if ro_total else None,
                "registrarMarks": round(reg_total * 0.45, 1) if reg_total else None,
                "vcMarks": round(vc_total * 0.45, 1) if vc_total else None,
            },
            {
                "key": "process_improvement",
                "title": "Process Digitization, Documentation & Record Management",
                "maxMarks": 20,
                "details": "Digitized inventory logs and automated monthly operational dashboards.",
                "selfMarks": round(self_total * 0.30, 1),
                "roMarks": round(ro_total * 0.30, 1) if ro_total else None,
                "registrarMarks": round(reg_total * 0.30, 1) if reg_total else None,
                "vcMarks": round(vc_total * 0.30, 1) if vc_total else None,
            },
            {
                "key": "team_support",
                "title": "Cross-Departmental Coordination & Event Support",
                "maxMarks": 20,
                "details": "Supported university convocation, NAAC peer visit, and exam logistics.",
                "selfMarks": round(self_total * 0.25, 1),
                "roMarks": round(ro_total * 0.25, 1) if ro_total else None,
                "registrarMarks": round(reg_total * 0.25, 1) if reg_total else None,
                "vcMarks": round(vc_total * 0.25, 1) if vc_total else None,
            },
        ],
        "partB": {
            "roRemarks": "Dependable performance and strong adherence to institutional procedures." if ro_total else "",
            "registrarRemarks": "Recommended for continued appreciation and skill upskilling." if reg_total else "",
            "vcRemarks": "Approved." if vc_total else "",
        },
        "totals": {
            "selfTotal": self_total,
            "roTotal": ro_total,
            "registrarTotal": reg_total,
            "vcTotal": vc_total,
        },
    }


async def seed_all():
    # 1. Create all 56 ORM tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2. Generate sample dummy PDF proofs
    proof_urls = {
        "journal": create_dummy_pdf("demo_proofs/Journal_Publication_Proof.pdf", "SCIE Journal Publication Proof", "Dummy proof PDF for localhost PBAS demonstration."),
        "fdp": create_dummy_pdf("demo_proofs/FDP_Certificate.pdf", "AICTE-ATAL FDP Completion Certificate", "Dummy FDP certificate for localhost PBAS demonstration."),
        "course": create_dummy_pdf("demo_proofs/Course_File_Verification.pdf", "Course File & CO-PO Attainment Verification", "Dummy course file proof for localhost PBAS demonstration."),
    }

    pw_hash = get_password_hash(DEMO_PASSWORD)

    async with AsyncSessionLocal() as db:
        # 3. Seed all 10 official schools
        schools_data = [
            ("SoCSEA", "School of Computer Science & Applications", "engineering", False, True, ["director", "dean", "vc"], [], "standard", "standard", "FORM_A", "Standard Appraisal", 1),
            ("SoBB", "School of Bio-Engineering & Bio Science", "engineering", False, True, ["director", "dean", "vc"], [], "standard", "standard", "FORM_A", "Standard Appraisal", 2),
            ("SoCE", "School of Continual Education", "engineering", False, True, ["director", "dean", "vc"], [], "standard", "standard", "FORM_A", "Standard Appraisal", 3),
            ("SoEMR", "School of Engineering, Management & Research", "engineering", True, True, ["hod", "director", "dean", "vc"], ["Mechanical Engineering", "Civil Engineering", "Chemical Engineering", "Semiconductor Engineering"], "standard", "standard", "FORM_A", "Standard Appraisal", 4),
            ("SoCM", "School of Commerce & Management", "non_engineering", False, True, ["director", "dean", "vc"], [], "standard", "standard", "FORM_A", "Standard Appraisal", 5),
            ("SoMCS", "School of Media & Communication Studies", "non_engineering", False, True, ["director", "dean", "vc"], [], "creative", "mediaCommunication", "FORM_B", "Creative Appraisal - Media Communication", 6),
            ("SoHSS", "School of Humanities and Social Sciences", "non_engineering", False, True, ["director", "dean", "vc"], [], "creative", "mediaCommunication", "FORM_B", "Creative Appraisal - Media Communication", 7),
            ("SoD", "School of Design", "non_engineering", False, True, ["director", "dean", "vc"], [], "creative", "designArts", "FORM_C", "Creative Appraisal - Design Arts", 8),
            ("SoAA", "School of Applied Arts", "non_engineering", False, True, ["director", "dean", "vc"], [], "creative", "designArts", "FORM_C", "Creative Appraisal - Design Arts", 9),
            ("CISR", "Center for Interdisciplinary Studies & Research", "cisr", False, False, ["center_head", "vc"], [], "standard", "standard", "FORM_A", "Standard Appraisal", 10),
        ]
        for (code, full_name, track, has_hod, has_dir, chain, depts, def_form, variant, ftype, flabel, order) in schools_data:
            db.add(School(
                code=code, full_name=full_name, track=track, has_hod=has_hod, has_director=has_dir,
                approval_chain=chain, departments=depts, default_form=def_form, form_variant=variant,
                form_type=ftype, form_label=flabel, active=True, order=order,
            ))

        # 4. Seed AppraisalConfig (Past Year closed + Current Year open) & ModuleConfig
        db.add(AppraisalConfig(
            academic_year=PAST_YEAR,
            is_open=False,
            submission_start=datetime(2026, 3, 1, tzinfo=timezone.utc),
            submission_end=datetime(2026, 5, 31, tzinfo=timezone.utc),
        ))
        db.add(AppraisalConfig(
            academic_year=CURR_YEAR,
            is_open=True,
            submission_start=NOW - timedelta(days=30),
            submission_end=NOW + timedelta(days=60),
        ))
        db.add(ModuleConfig(id=1, appraisal_module_enabled=True, self_appraisal_enabled=True, peer_review_enabled=False))

        # 5. Seed NT Designations & Workflow Templates
        d_ro = NTDesignation(name="Reporting Officer", description="First approver for non-teaching staff appraisals", is_system=True, is_active=True)
        d_reg = NTDesignation(name="Registrar", description="Reviews after Reporting Officer", is_system=True, is_active=True)
        d_vc = NTDesignation(name="VC", description="Final approver — Vice Chancellor", is_system=True, is_active=True)
        db.add_all([d_ro, d_reg, d_vc])
        await db.flush()

        tpl_std = NTWorkflowTemplate(name="Standard NT Flow", description="Reporting Officer → Registrar → VC", is_active=True, is_default=True)
        tpl_dir = NTWorkflowTemplate(name="Direct to Registrar", description="Registrar → VC (skips Reporting Officer)", is_active=True, is_default=False)
        db.add_all([tpl_std, tpl_dir])
        await db.flush()

        db.add_all([
            NTWorkflowTemplateStep(template_id=tpl_std.id, step_no=1, designation_id=d_ro.id, is_required=True),
            NTWorkflowTemplateStep(template_id=tpl_std.id, step_no=2, designation_id=d_reg.id, is_required=True),
            NTWorkflowTemplateStep(template_id=tpl_std.id, step_no=3, designation_id=d_vc.id, is_required=True),
            NTWorkflowTemplateStep(template_id=tpl_dir.id, step_no=1, designation_id=d_reg.id, is_required=True),
            NTWorkflowTemplateStep(template_id=tpl_dir.id, step_no=2, designation_id=d_vc.id, is_required=True),
            NTWorkflowAssignment(template_id=tpl_std.id, appraisal_role="non_teaching_staff"),
            NTWorkflowAssignment(template_id=tpl_dir.id, appraisal_role="reporting_officer"),
        ])

        # 6. Seed 25 Synthetic Users across ALL roles & schools
        users_spec = [
            # Admins
            dict(email="superadmin@demo.dypiu.ac.in", full_name="Dr. Vikram Deshmukh", employee_id="DEMO-ADM-001", designation="Chief PBAS Administrator", qualification="Ph.D.", school="SoCSEA", department="Administration", appraisal_role="super_admin", teaching_experience="16 Years"),
            dict(email="admin@demo.dypiu.ac.in", full_name="Ms. Meera Kulkarni", employee_id="DEMO-ADM-002", designation="IQAC Coordinator", qualification="M.Tech", school="SoCSEA", department="IQAC", appraisal_role="admin", teaching_experience="10 Years"),
            # University Leadership
            dict(email="vc@demo.dypiu.ac.in", full_name="Prof. Dr. Rajeshwar Rao", employee_id="DEMO-VC-001", designation="Vice Chancellor", qualification="Ph.D.", school="Administration", department="Vice Chancellor Office", appraisal_role="vc", teaching_experience="28 Years"),
            dict(email="registrar@demo.dypiu.ac.in", full_name="Dr. Sanjay Gokhale", employee_id="DEMO-REG-001", designation="Registrar", qualification="Ph.D.", school="Administration", department="Registrar Office", appraisal_role="registrar", teaching_experience="22 Years"),
            dict(email="dean.eng@demo.dypiu.ac.in", full_name="Dr. Anand Joshi", employee_id="DEMO-DEAN-001", designation="Dean - Engineering", qualification="Ph.D.", school="engineering", department="Engineering Division", appraisal_role="dean", teaching_experience="20 Years"),
            dict(email="dean.noneng@demo.dypiu.ac.in", full_name="Dr. Kavita Nair", employee_id="DEMO-DEAN-002", designation="Dean - Non-Engineering", qualification="Ph.D.", school="non_engineering", department="Non-Engineering Division", appraisal_role="dean", teaching_experience="19 Years"),
            # Directors, HODs, Center Head
            dict(email="director.socsea@demo.dypiu.ac.in", full_name="Dr. Pradeep Sharma", employee_id="DEMO-DIR-001", designation="Director - SoCSEA", qualification="Ph.D.", school="SoCSEA", department="Computer Science", appraisal_role="director", teaching_experience="18 Years"),
            dict(email="director.soemr@demo.dypiu.ac.in", full_name="Dr. Mahesh Bhosale", employee_id="DEMO-DIR-002", designation="Director - SoEMR", qualification="Ph.D.", school="SoEMR", department="Engineering", appraisal_role="director", teaching_experience="19 Years"),
            dict(email="director.sod@demo.dypiu.ac.in", full_name="Prof. Snehal Patwardhan", employee_id="DEMO-DIR-003", designation="Director - SoD", qualification="M.Des", school="SoD", department="Design", appraisal_role="director", teaching_experience="15 Years"),
            dict(email="director.somcs@demo.dypiu.ac.in", full_name="Dr. Rohini Chitale", employee_id="DEMO-DIR-004", designation="Director - SoMCS", qualification="Ph.D.", school="SoMCS", department="Media & Communication", appraisal_role="director", teaching_experience="16 Years"),
            dict(email="hod.mech@demo.dypiu.ac.in", full_name="Dr. Vivek Pawar", employee_id="DEMO-HOD-001", designation="Head of Department", qualification="Ph.D.", school="SoEMR", department="Mechanical Engineering", appraisal_role="hod", teaching_experience="15 Years"),
            dict(email="centerhead.cisr@demo.dypiu.ac.in", full_name="Dr. Siddharth Menon", employee_id="DEMO-CH-001", designation="Center Head - CISR", qualification="Ph.D.", school="CISR", department="Interdisciplinary Research", appraisal_role="center_head", teaching_experience="17 Years"),
            # Faculty (SoCSEA - 5 faculty covering every status!)
            dict(email="faculty.socsea1@demo.dypiu.ac.in", full_name="Dr. Aarav Mehta", employee_id="DEMO-FAC-101", designation="Associate Professor", qualification="Ph.D.", school="SoCSEA", department="Computer Science", appraisal_role="faculty", teaching_experience="11 Years"),
            dict(email="faculty.socsea2@demo.dypiu.ac.in", full_name="Prof. Priya Iyer", employee_id="DEMO-FAC-102", designation="Assistant Professor", qualification="M.Tech", school="SoCSEA", department="Computer Science", appraisal_role="faculty", teaching_experience="6 Years"),
            dict(email="faculty.socsea3@demo.dypiu.ac.in", full_name="Dr. Rohan Verma", employee_id="DEMO-FAC-103", designation="Associate Professor", qualification="Ph.D.", school="SoCSEA", department="Data Science", appraisal_role="faculty", teaching_experience="9 Years"),
            dict(email="faculty.socsea4@demo.dypiu.ac.in", full_name="Dr. Neha Kapoor", employee_id="DEMO-FAC-104", designation="Professor", qualification="Ph.D.", school="SoCSEA", department="Artificial Intelligence", appraisal_role="faculty", teaching_experience="14 Years"),
            dict(email="faculty.socsea5@demo.dypiu.ac.in", full_name="Prof. Kiran Desai", employee_id="DEMO-FAC-105", designation="Assistant Professor", qualification="M.Tech", school="SoCSEA", department="Cybersecurity", appraisal_role="faculty", teaching_experience="7 Years"),
            # Faculty (SoEMR - HOD Track!)
            dict(email="faculty.soemr1@demo.dypiu.ac.in", full_name="Dr. Nikhil Kulkarni", employee_id="DEMO-FAC-201", designation="Associate Professor", qualification="Ph.D.", school="SoEMR", department="Mechanical Engineering", appraisal_role="faculty", teaching_experience="10 Years"),
            dict(email="faculty.soemr2@demo.dypiu.ac.in", full_name="Prof. Swati Joshi", employee_id="DEMO-FAC-202", designation="Assistant Professor", qualification="M.E.", school="SoEMR", department="Mechanical Engineering", appraisal_role="faculty", teaching_experience="5 Years"),
            # Faculty (Creative Design SoD, Creative Media SoMCS, CISR)
            dict(email="faculty.sod1@demo.dypiu.ac.in", full_name="Prof. Rhea Deshpande", employee_id="DEMO-FAC-301", designation="Assistant Professor", qualification="M.Des", school="SoD", department="Product Design", appraisal_role="faculty", teaching_experience="7 Years"),
            dict(email="faculty.somcs1@demo.dypiu.ac.in", full_name="Dr. Kabir Malhotra", employee_id="DEMO-FAC-401", designation="Associate Professor", qualification="Ph.D.", school="SoMCS", department="Digital Media", appraisal_role="faculty", teaching_experience="12 Years"),
            dict(email="faculty.cisr1@demo.dypiu.ac.in", full_name="Dr. Tanvi Banerjee", employee_id="DEMO-FAC-501", designation="Research Fellow", qualification="Ph.D.", school="CISR", department="Interdisciplinary Research", appraisal_role="faculty", teaching_experience="8 Years"),
            # Non-Teaching Staff + Reporting Officer
            dict(email="ro.admin@demo.dypiu.ac.in", full_name="Mr. Suresh Patil", employee_id="DEMO-RO-001", designation="Reporting Officer", qualification="MBA", school="Administration", department="Administration", appraisal_role="reporting_officer", teaching_experience="12 Years", reports_to_registrar=True, registrar_email="registrar@demo.dypiu.ac.in"),
            dict(email="staff.it@demo.dypiu.ac.in", full_name="Mr. Aditya Shinde", employee_id="DEMO-NT-001", designation="System Administrator", qualification="B.E. IT", school="Administration", department="IT Support", appraisal_role="non_teaching_staff", teaching_experience="6 Years", reporting_officer_email="ro.admin@demo.dypiu.ac.in", registrar_email="registrar@demo.dypiu.ac.in"),
            dict(email="staff.lib@demo.dypiu.ac.in", full_name="Ms. Pooja Sawant", employee_id="DEMO-NT-002", designation="Assistant Librarian", qualification="M.Lib.I.Sc", school="Administration", department="Central Library", appraisal_role="non_teaching_staff", teaching_experience="8 Years", reporting_officer_email="ro.admin@demo.dypiu.ac.in", registrar_email="registrar@demo.dypiu.ac.in"),
        ]

        user_objs = {}
        for u in users_spec:
            fp = FacultyProfile(
                email=u["email"],
                password_hash=pw_hash,
                employee_id=u["employee_id"],
                full_name=u["full_name"],
                qualification=u["qualification"],
                designation=u["designation"],
                department=u["department"],
                school=u["school"],
                teaching_experience=u["teaching_experience"],
                phone="9000000000",
                academic_year=CURR_YEAR,
                appraisal_role=u["appraisal_role"],
                is_verified=True,
                is_active=True,
                reports_to_registrar=u.get("reports_to_registrar", False),
                reporting_officer_email=u.get("reporting_officer_email"),
                registrar_email=u.get("registrar_email"),
            )
            db.add(fp)
            user_objs[u["email"]] = (fp, u)
        await db.flush()

        # Seed SoEMR departments + RoleAssignments
        super_admin_id = user_objs["superadmin@demo.dypiu.ac.in"][0].id
        registrar_id = user_objs["registrar@demo.dypiu.ac.in"][0].id
        for dept_name in ["Mechanical Engineering", "Civil Engineering", "Chemical Engineering", "Semiconductor Engineering"]:
            d_obj = Department(school_code="SoEMR", name=dept_name, status="active", created_by=super_admin_id)
            db.add(d_obj)
            await db.flush()
            if dept_name == "Mechanical Engineering":
                db.add(RoleAssignment(
                    role_type="HOD", scope_type="department", scope_id=str(d_obj.id),
                    user_id=user_objs["hod.mech@demo.dypiu.ac.in"][0].id,
                    status="active", academic_year=CURR_YEAR, created_by=super_admin_id,
                ))

        # Helper to seed a full faculty appraisal record for a given year & workflow stage
        async def seed_faculty_appraisal(
            email: str,
            year: str,
            stage: str,  # "Draft" | "Pending HOD Review" | "Pending Director Review" | "Pending Center Head Review" | "Pending Dean Review" | "Pending VC Review" | "Reviewed" | "HOD Rejected"
            seed_idx: int,
            days_ago: int = 10,
        ):
            _, u = user_objs[email]
            school = u["school"]
            dir_email = {
                "SoCSEA": "director.socsea@demo.dypiu.ac.in",
                "SoEMR": "director.soemr@demo.dypiu.ac.in",
                "SoD": "director.sod@demo.dypiu.ac.in",
                "SoMCS": "director.somcs@demo.dypiu.ac.in",
            }.get(school, "director.socsea@demo.dypiu.ac.in")
            dean_email = "dean.eng@demo.dypiu.ac.in" if school in ("SoCSEA", "SoEMR", "SoBB", "SoCE") else "dean.noneng@demo.dypiu.ac.in"

            # Determine which reviewers have already reviewed this stage
            completed_roles = []
            if stage == "HOD Rejected":
                completed_roles = [("hod", "hod.mech@demo.dypiu.ac.in", 0.92, "HOD Rejected", "Please attach SCIE indexing proof for Journal #1 and update course file attainment summary before resubmitting.")]
            elif stage == "Pending Director Review" and school == "SoEMR":
                completed_roles = [("hod", "hod.mech@demo.dypiu.ac.in", 0.95, "Pending Director Review", "Strong teaching engagement and departmental NBA coordination.")]
            elif stage == "Pending Dean Review":
                if school == "SoEMR":
                    completed_roles.append(("hod", "hod.mech@demo.dypiu.ac.in", 0.95, "Pending Director Review", "Verified teaching and project guidance records."))
                completed_roles.append(("director", dir_email, 0.94, "Pending Dean Review", "Consistent academic delivery and quality publications. Recommended."))
            elif stage == "Pending VC Review":
                if school == "CISR":
                    completed_roles.append(("center_head", "centerhead.cisr@demo.dypiu.ac.in", 0.96, "Pending VC Review", "High-impact interdisciplinary research output."))
                else:
                    if school == "SoEMR":
                        completed_roles.append(("hod", "hod.mech@demo.dypiu.ac.in", 0.95, "Pending Director Review", "Verified departmental records."))
                    completed_roles.append(("director", dir_email, 0.94, "Pending Dean Review", "Strong contribution to school quality metrics."))
                    completed_roles.append(("dean", dean_email, 0.93, "Pending VC Review", "Commendable research & teaching balance. Recommended for VC final approval."))
            elif stage == "Reviewed":
                if school == "CISR":
                    completed_roles.append(("center_head", "centerhead.cisr@demo.dypiu.ac.in", 0.96, "Pending VC Review", "Excellent interdisciplinary deliverables."))
                else:
                    if school == "SoEMR":
                        completed_roles.append(("hod", "hod.mech@demo.dypiu.ac.in", 0.96, "Pending Director Review", "Verified all Part A & B proofs."))
                    completed_roles.append(("director", dir_email, 0.95, "Pending Dean Review", "Strong teaching scores and research output."))
                    completed_roles.append(("dean", dean_email, 0.94, "Pending VC Review", "Consistent high performance across academic indicators."))
                completed_roles.append(("vc", "vc@demo.dypiu.ac.in", 0.94, "Reviewed", "Final appraisal approved. Keep up the excellent academic and research standards."))

            part_d_released = stage in ("Pending VC Review", "Reviewed")
            rv_mults = {r[0]: r[2] for r in completed_roles}
            if part_d_released:
                rv_mults["registrar"] = 1.0

            payload, totals = build_standard_form_payload(u, year, seed_offset=seed_idx, proof_urls=proof_urls, reviewer_scores=rv_mults)
            ts = NOW - timedelta(days=days_ago)

            db.add(AppraisalSnapshot(
                faculty_email=email,
                academic_year=year,
                payload=payload,
                created_at=ts,
                updated_at=ts,
            ))

            # Link sample documents in appraisal_documents
            db.add_all([
                AppraisalDocument(
                    faculty_email=email, academic_year=year, form_family="standard",
                    section="journals", section_title="Journal Publications", max_marks=30,
                    row_no=1, doc_key="journals-0", file_name="Journal_Publication_Proof.pdf",
                    file_type="application/pdf", file_url=proof_urls["journal"],
                    storage_path="demo_proofs/Journal_Publication_Proof.pdf", uploaded_at=ts,
                ),
                AppraisalDocument(
                    faculty_email=email, academic_year=year, form_family="standard",
                    section="fdps", section_title="Self Development / FDP", max_marks=15,
                    row_no=1, doc_key="fdps-0", file_name="FDP_Certificate.pdf",
                    file_type="application/pdf", file_url=proof_urls["fdp"],
                    storage_path="demo_proofs/FDP_Certificate.pdf", uploaded_at=ts,
                ),
            ])

            # Insert normalized Part A & B summary rows for analytics/exports
            db.add(ma.TeachingProcess(
                faculty_email=email, academic_year=year, form_family="standard",
                section_title="Teaching Process", max_marks=20, row_no=1,
                semester=f"Odd {year[:4]}", course_code=f"CS{301 + seed_idx}",
                planned_classes=42, conducted_classes=41,
                score=Decimal(str(payload["form"]["lectures"][0]["score"])),
            ))
            db.add(mb.JournalPublication(
                faculty_email=email, academic_year=year, form_family="standard",
                section_title="Journal Publications", max_marks=30, row_no=1,
                title=payload["form"]["journals"][0]["title"],
                journal=payload["form"]["journals"][0]["journal"],
                issn="2169-3536", indexing="SCIE / Scopus",
                score=Decimal(str(payload["form"]["journals"][0]["score"])),
            ))

            if stage != "Draft":
                decl = Declaration(
                    faculty_email=email,
                    academic_year=year,
                    part_a_total=Decimal(str(totals["partATotal"])),
                    part_b_total=Decimal(str(totals["partBTotal"])),
                    part_c_total=Decimal(str(totals["partCTotal"])),
                    part_d_total=Decimal(str(totals["partDTotal"])),
                    grand_total=Decimal(str(totals["grandTotal"])),
                    status=stage,
                    submission_attempt=1,
                    submitted_at=ts,
                    part_d_status="released" if part_d_released else "pending",
                    part_d_released_at=(ts + timedelta(days=2)) if part_d_released else None,
                    part_d_released_by=registrar_id if part_d_released else None,
                    created_at=ts,
                    updated_at=ts,
                )
                db.add(decl)

                for step_i, (r_role, r_email, mult, r_status, r_remarks) in enumerate(completed_roles):
                    pa = round(totals["partATotal"] * mult, 1)
                    pb = round(totals["partBTotal"] * mult, 1)
                    pc = round(totals["partCTotal"] * mult, 1)
                    pd = totals["partDTotal"] if part_d_released else 0.0
                    tot = round(pa + pb + pc + pd, 1)
                    rev_ts = ts + timedelta(days=step_i + 1)
                    db.add(AppraisalReview(
                        faculty_email=email,
                        academic_year=year,
                        reviewer_email=r_email,
                        reviewer_role=r_role,
                        part_a_score=Decimal(str(pa)),
                        part_b_score=Decimal(str(pb)),
                        part_c_score=Decimal(str(pc)),
                        part_d_score=Decimal(str(pd)),
                        total_score=Decimal(str(tot)),
                        remarks=r_remarks,
                        section_scores={"partATotal": pa, "partBTotal": pb, "partCTotal": pc, "partDTotal": pd, "grandTotal": tot},
                        status=r_status,
                        registrar_part_d_score=Decimal(str(pd)) if part_d_released else None,
                        reviewed_at=rev_ts,
                    ))
                    db.add(ReviewerSnapshot(
                        faculty_email=email,
                        academic_year=year,
                        reviewer_email=r_email,
                        reviewer_role=r_role,
                        payload=payload,
                        created_at=rev_ts,
                        updated_at=rev_ts,
                    ))

                # Registrar Part D review entry when released
                if part_d_released:
                    db.add(AppraisalReview(
                        faculty_email=email,
                        academic_year=year,
                        reviewer_email="registrar@demo.dypiu.ac.in",
                        reviewer_role="registrar",
                        part_a_score=Decimal("0"),
                        part_b_score=Decimal("0"),
                        part_c_score=Decimal("0"),
                        part_d_score=Decimal(str(totals["partDTotal"])),
                        total_score=Decimal(str(totals["partDTotal"])),
                        remarks="Attendance, leave compliance, and institutional discipline verified.",
                        section_scores={"partDTotal": totals["partDTotal"]},
                        status="Released",
                        registrar_part_d_score=Decimal(str(totals["partDTotal"])),
                        reviewed_at=ts + timedelta(days=2),
                    ))

                db.add(ActivityLog(
                    type="submission" if not completed_roles else "review",
                    title=f"{u['full_name']} — {stage} ({year})",
                    detail=f"Appraisal record for {u['full_name']} ({school}) is in state '{stage}'.",
                    meta={"email": email, "school": school, "status": stage, "year": year},
                    academic_year=year,
                    created_at=ts,
                ))

        # 7. Seed ALL 10 Faculty Members for BOTH Past Year (2025-2026) AND Current Year (2026-2027)
        faculty_plan = [
            # (email, current_year_2026_2027_status, seed_idx)
            ("faculty.socsea1@demo.dypiu.ac.in", "Pending Director Review", 1),
            ("faculty.socsea2@demo.dypiu.ac.in", "Draft", 2),
            ("faculty.socsea3@demo.dypiu.ac.in", "Pending Dean Review", 3),
            ("faculty.socsea4@demo.dypiu.ac.in", "Pending VC Review", 4),
            ("faculty.socsea5@demo.dypiu.ac.in", "Reviewed", 5),
            ("faculty.soemr1@demo.dypiu.ac.in", "Pending HOD Review", 6),
            ("faculty.soemr2@demo.dypiu.ac.in", "HOD Rejected", 7),
            ("faculty.sod1@demo.dypiu.ac.in", "Pending Director Review", 8),
            ("faculty.somcs1@demo.dypiu.ac.in", "Pending Dean Review", 9),
            ("faculty.cisr1@demo.dypiu.ac.in", "Pending Center Head Review", 10),
        ]

        for email, curr_stage, idx in faculty_plan:
            # Past year (2025-2026): ALL completed & finalized!
            await seed_faculty_appraisal(email, PAST_YEAR, "Reviewed", seed_idx=idx, days_ago=240 + idx * 3)
            # Current year (2026-2027): Rich mix of every live workflow stage!
            await seed_faculty_appraisal(email, CURR_YEAR, curr_stage, seed_idx=idx, days_ago=5 + idx)

        # Also give HOD & Director their own past-year finalized appraisals so they see history too
        await seed_faculty_appraisal("hod.mech@demo.dypiu.ac.in", PAST_YEAR, "Reviewed", seed_idx=11, days_ago=260)
        await seed_faculty_appraisal("director.socsea@demo.dypiu.ac.in", PAST_YEAR, "Reviewed", seed_idx=12, days_ago=255)

        # 8. Seed Non-Teaching Staff Appraisals for BOTH 2025-2026 (Reviewed) and 2026-2027 (Pending RO & Pending Registrar)
        nt_plan = [
            ("staff.it@demo.dypiu.ac.in", PAST_YEAR, "Reviewed", 62.0, 59.0, 58.0, 58.0),
            ("staff.it@demo.dypiu.ac.in", CURR_YEAR, "Pending RO Review", 64.0, 0.0, 0.0, 0.0),
            ("staff.lib@demo.dypiu.ac.in", PAST_YEAR, "Reviewed", 65.0, 62.0, 61.0, 61.0),
            ("staff.lib@demo.dypiu.ac.in", CURR_YEAR, "Pending Registrar Review", 66.0, 63.0, 0.0, 0.0),
        ]
        for st_email, yr, st_status, s_tot, ro_tot, reg_tot, vc_tot in nt_plan:
            _, u = user_objs[st_email]
            nt_payload = build_nt_payload(u, yr, s_tot, ro_tot, reg_tot, vc_tot)
            ts = NOW - timedelta(days=250 if yr == PAST_YEAR else 4)
            nt_app = NonTeachingAppraisal(
                staff_email=st_email,
                academic_year=yr,
                payload=nt_payload,
                status=st_status,
                self_total=Decimal(str(s_tot)),
                ro_total=Decimal(str(ro_tot)),
                registrar_total=Decimal(str(reg_tot)),
                vc_total=Decimal(str(vc_tot)),
                submitted_at=ts,
                ro_reviewed_at=(ts + timedelta(days=1)) if ro_tot else None,
                registrar_reviewed_at=(ts + timedelta(days=2)) if reg_tot else None,
                vc_reviewed_at=(ts + timedelta(days=3)) if vc_tot else None,
            )
            db.add(nt_app)
            await db.flush()

            # Workflow instance
            cur_step = 1 if st_status == "Pending RO Review" else (2 if st_status == "Pending Registrar Review" else 3)
            inst_status = "COMPLETED" if st_status == "Reviewed" else "PENDING"
            inst = NTWorkflowInstance(
                appraisal_id=nt_app.id,
                template_id=tpl_std.id,
                staff_email=st_email,
                academic_year=yr,
                current_step=cur_step,
                status=inst_status,
            )
            db.add(inst)
            await db.flush()
            for step_no, desig, rev_email, score_v in [
                (1, "Reporting Officer", "ro.admin@demo.dypiu.ac.in", ro_tot),
                (2, "Registrar", "registrar@demo.dypiu.ac.in", reg_tot),
                (3, "VC", "vc@demo.dypiu.ac.in", vc_tot),
            ]:
                if inst_status == "COMPLETED" or step_no < cur_step:
                    st_step = "APPROVED"
                elif step_no == cur_step:
                    st_step = "PENDING"
                else:
                    st_step = "WAITING"
                db.add(NTWorkflowInstanceStep(
                    instance_id=inst.id,
                    step_no=step_no,
                    designation=desig,
                    reviewer_email=rev_email if st_step == "APPROVED" else None,
                    status=st_step,
                    score=Decimal(str(score_v)) if st_step == "APPROVED" else None,
                    remarks="Verified and recommended." if st_step == "APPROVED" else None,
                    reviewed_at=ts + timedelta(days=step_no) if st_step == "APPROVED" else None,
                ))

        # 9. Seed Announcements & Sample Feedback Tickets
        db.add_all([
            Announcement(
                title=f"PBAS Submission Window Open for AY {CURR_YEAR}",
                body=f"The Performance-Based Appraisal System (PBAS) portal is now open for Academic Year {CURR_YEAR}. Faculty and Non-Teaching staff are requested to upload supporting proof PDFs and submit before the deadline.",
                audience="all",
                is_active=True,
                created_by="superadmin@demo.dypiu.ac.in",
            ),
            Announcement(
                title="Attention Reviewers: Multi-Tier Evaluation Guidelines",
                body="HODs, School Directors, Deans, and Registrar are requested to verify uploaded proof documents and provide constructive remarks before forwarding appraisals to the next tier.",
                audience="hod,director,dean,registrar",
                is_active=True,
                created_by="admin@demo.dypiu.ac.in",
            ),
            Announcement(
                title=f"Previous Year ({PAST_YEAR}) Finalized Reports Available",
                body=f"Completed appraisal summaries for Academic Year {PAST_YEAR} are archived in read-only mode under Previous Year Report.",
                audience="faculty",
                is_active=True,
                created_by="superadmin@demo.dypiu.ac.in",
            ),
        ])

        db.add_all([
            Feedback(
                name="Dr. Aarav Mehta",
                email="faculty.socsea1@demo.dypiu.ac.in",
                category="feature_request",
                subject="Bulk PDF download for uploaded certificates",
                message="It would be helpful to download all supporting proof PDFs for an appraisal year in a single ZIP archive.",
                status="reviewed",
                submitted_at=NOW - timedelta(days=6),
            ),
            Feedback(
                name="Prof. Rhea Deshpande",
                email="faculty.sod1@demo.dypiu.ac.in",
                category="general",
                subject="Creative Design Arts Form C layout works smoothly",
                message="The new Design Arts form variant and live score capping make self-assessment much faster than the legacy spreadsheet.",
                status="new",
                submitted_at=NOW - timedelta(days=2),
            ),
        ])

        await db.commit()

    print("=" * 68)
    print(f"SUCCESS: Seeded localhost demo DB -> {DB_PATH}")
    print(f"  - Schools:        10 (SoCSEA, SoEMR, SoD, SoMCS, CISR, etc.)")
    print(f"  - Academic Years: {PAST_YEAR} (Closed/Finalized) & {CURR_YEAR} (Open/Live)")
    print(f"  - Demo Accounts:  {len(users_spec)} (Password for all: {DEMO_PASSWORD})")
    print(f"  - Proof PDFs:     {UPLOADS_DIR / 'demo_proofs'}")
    print("=" * 68)


if __name__ == "__main__":
    asyncio.run(seed_all())
