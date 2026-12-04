"""
Security regression tests covering the Dec 2026 incident fixes:
1. Public /auth/register privilege escalation prevention + ALLOW_REGISTRATIONS flag
2. /auth/login email verification enforcement (no silent auto-verify)
3. Director-authenticated HOD registration via /auth/register
4. /upload and /upload/view path traversal, disallowed extensions, and XSS headers
5. /admin/restore/db SQL dump RCE validation (psql meta-commands & COPY PROGRAM)
6. /admin/restore/uploads Zip Slip and disallowed file extension prevention
7. /admin/config secret masking and newline injection prevention
"""

import io
import os
import tempfile
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from src.setup.database import AsyncSessionLocal
from src.models.core import FacultyProfile
from src.setup.local_auth import create_access_token, get_password_hash
from src.api.v1.admin import _validate_sql_dump_safe


async def _seed_user(email: str, role: str = "faculty", school: str = "SoCSEA", is_verified: bool = True, is_active: bool = True):
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(FacultyProfile).where(FacultyProfile.email == email))
        user = res.scalar_one_or_none()
        if not user:
            user = FacultyProfile(
                email=email,
                password_hash=get_password_hash("StrongPass123!"),
                full_name=f"Test {role}",
                appraisal_role=role,
                school=school,
                department="Computer Science",
                is_verified=is_verified,
                is_active=is_active,
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
        return user


def _auth_header(user: FacultyProfile) -> dict:
    token = create_access_token({"sub": str(user.id), "email": user.email, "appraisal_role": user.appraisal_role})
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. Registration privilege escalation & login verification
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("role", [
    "super_admin", "admin", "developer", "hr", "vc", "dean",
    "registrar", "director", "hod", "center_head", "reporting_officer",
])
async def test_public_register_blocks_privileged_roles(client, role):
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": f"attacker_{role}@test.com",
            "password": "StrongPass123!",
            "full_name": "Attacker",
            "appraisal_role": role,
            "school": "SoCSEA",
        },
    )
    assert resp.status_code == 403, f"Role {role} should be blocked on public register"


@pytest.mark.asyncio
async def test_unverified_self_registered_user_cannot_login(client):
    email = "unverified_fac@test.com"
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPass123!",
            "full_name": "New Faculty",
            "appraisal_role": "faculty",
            "school": "SoCSEA",
        },
    )
    assert reg.status_code == 200

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert login.status_code == 403
    assert "verify" in login.json().get("detail", "").lower()


@pytest.mark.asyncio
async def test_director_can_register_hod_in_own_school_only(client):
    director = await _seed_user("sec_director@test.com", role="director", school="SoCSEA")
    headers = _auth_header(director)

    # Allowed: HOD in own school
    ok_resp = await client.post(
        "/api/v1/auth/register",
        headers=headers,
        json={
            "email": "sec_new_hod@test.com",
            "password": "StrongPass123!",
            "full_name": "New HOD",
            "appraisal_role": "hod",
            "school": "SoCSEA",
            "department": "CSE",
        },
    )
    assert ok_resp.status_code == 200

    # Blocked: super_admin
    bad_role = await client.post(
        "/api/v1/auth/register",
        headers=headers,
        json={
            "email": "sec_bad_sa@test.com",
            "password": "StrongPass123!",
            "full_name": "Escalated",
            "appraisal_role": "super_admin",
            "school": "SoCSEA",
        },
    )
    assert bad_role.status_code == 403

    # Blocked: HOD in another school
    bad_school = await client.post(
        "/api/v1/auth/register",
        headers=headers,
        json={
            "email": "sec_other_school_hod@test.com",
            "password": "StrongPass123!",
            "full_name": "Other School HOD",
            "appraisal_role": "hod",
            "school": "SoD",
        },
    )
    assert bad_school.status_code == 403


# ---------------------------------------------------------------------------
# 2. Upload path traversal & file extension allowlist
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("filename", [
    "shell.php", "test.phtml", "x.phar", "x.pht", "x.php5",
    "xss.html", "xss.svg", "evil.js", "run.sh", "payload.py",
])
async def test_upload_blocks_dangerous_extensions(client, filename):
    fac = await _seed_user("sec_uploader@test.com", role="faculty")
    resp = await client.post(
        "/api/v1/upload",
        headers=_auth_header(fac),
        files={"file": (filename, b"<?php echo 1; ?>", "application/octet-stream")},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", [
    "../public", "../../etc", "/etc", "a/../../b", "..\\public",
])
async def test_upload_blocks_folder_traversal(client, folder):
    fac = await _seed_user("sec_uploader@test.com", role="faculty")
    resp = await client.post(
        "/api/v1/upload",
        headers=_auth_header(fac),
        data={"folder": folder},
        files={"file": ("doc.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_upload_accepts_valid_pdf_and_view_sets_nosniff(client, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("USE_LOCAL_STORAGE", "true")
    fac = await _seed_user("sec_uploader@test.com", role="faculty")
    resp = await client.post(
        "/api/v1/upload",
        headers=_auth_header(fac),
        data={"folder": "evidence/part_a"},
        files={"file": ("certificate.pdf", b"%PDF-1.4 valid", "application/pdf")},
    )
    assert resp.status_code == 200
    view_url = resp.json()["url"]
    view_resp = await client.get(view_url)
    assert view_resp.status_code == 200
    assert view_resp.headers.get("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_upload_view_blocks_traversal(client, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("USE_LOCAL_STORAGE", "true")
    resp = await client.get("/api/v1/upload/view/..%2F..%2Fetc%2Fpasswd")
    assert resp.status_code in (400, 403, 404)


# ---------------------------------------------------------------------------
# 3. SQL dump validator (blocks psql RCE, accepts real pg_dump backups)
# ---------------------------------------------------------------------------

def test_sql_dump_validator_accepts_real_backup():
    backup_path = Path(__file__).resolve().parent.parent / "db_backup_2026-11-06.sql"
    if backup_path.exists():
        _validate_sql_dump_safe(str(backup_path))


@pytest.mark.parametrize("payload", [
    r"\! id",
    r"SELECT 1; \! whoami",
    r"\i /etc/passwd",
    r"\ir /tmp/evil.sql",
    r"\o /tmp/out",
    r"\gexec",
    r"\copy faculty_profiles TO PROGRAM 'id'",
    r"COPY faculty_profiles FROM PROGRAM 'cat /etc/passwd';",
    r"SELECT lo_import('/etc/passwd');",
    r"SELECT pg_read_file('/etc/passwd');",
    r"CREATE FUNCTION x() RETURNS void AS '/tmp/x.so' LANGUAGE C;",
])
def test_sql_dump_validator_blocks_rce_payloads(payload, tmp_path):
    sql_file = tmp_path / "evil.sql"
    sql_file.write_text(payload + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        _validate_sql_dump_safe(str(sql_file))


# ---------------------------------------------------------------------------
# 4. Zip Slip & disallowed extensions on /admin/restore/uploads
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_restore_uploads_blocks_zip_slip_and_php(client, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "uploads"))
    sa = await _seed_user("sec_superadmin@test.com", role="super_admin")
    headers = _auth_header(sa)

    # Zip Slip payload
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../escaped.pdf", b"%PDF-1.4")
    buf.seek(0)
    resp = await client.post(
        "/api/v1/admin/restore/uploads",
        headers=headers,
        files={"file": ("backup.zip", buf.read(), "application/zip")},
    )
    assert resp.status_code == 400
    assert not (tmp_path / "escaped.pdf").exists()

    # Disallowed PHP extension inside zip
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zf.writestr("2026-2027/shell.php", b"disallowed php test content")
    buf2.seek(0)
    resp2 = await client.post(
        "/api/v1/admin/restore/uploads",
        headers=headers,
        files={"file": ("backup.zip", buf2.read(), "application/zip")},
    )
    assert resp2.status_code == 400, resp2.text


# ---------------------------------------------------------------------------
# 5. Admin config secret masking & newline injection prevention
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_admin_config_masks_secrets_and_blocks_newlines(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MAIL_USERNAME=test@dypiu.ac.in\nMAIL_PASSWORD=SuperSecretSMTP!\n", encoding="utf-8")

    admin = await _seed_user("sec_admin@test.com", role="admin")
    headers = _auth_header(admin)

    get_resp = await client.get("/api/v1/admin/config", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["MAIL_PASSWORD"] == "********"

    # Newline injection attempt
    bad_put = await client.put(
        "/api/v1/admin/config",
        headers=headers,
        json={"MAIL_USERNAME": "a@b.com\nJWT_SECRET_KEY=hacked"},
    )
    assert bad_put.status_code == 400

    # Saving masked placeholder preserves original password
    ok_put = await client.put(
        "/api/v1/admin/config",
        headers=headers,
        json={"MAIL_PASSWORD": "********", "MAIL_USERNAME": "updated@dypiu.ac.in"},
    )
    assert ok_put.status_code == 200
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "SuperSecretSMTP!" in env_text


# ---------------------------------------------------------------------------
# 6. HOD listing requires authentication (no unauthenticated email harvesting)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_school_hods_requires_authentication(client):
    unauth = await client.get("/api/v1/schools/SoCSEA/hods")
    assert unauth.status_code == 401

    fac = await _seed_user("sec_hod_reader@test.com", role="faculty")
    auth = await client.get("/api/v1/schools/SoCSEA/hods", headers=_auth_header(fac))
    assert auth.status_code == 200
