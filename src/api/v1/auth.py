from fastapi import APIRouter, Depends, Header, HTTPException, Request, status, UploadFile, File
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel, EmailStr
from dotenv import load_dotenv
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser, get_current_user, normalize_role, normalize_school
from src.setup.local_auth import create_access_token, verify_password, get_password_hash, decode_access_token
from src.models.core import FacultyProfile, PasswordResetToken, MfaOtp
from src.schema.core import FacultyProfileCreate, FacultyProfileUpdate
from src.crud.core import get_faculty_by_email
from src.setup.email_utils import send_verification_email, send_reset_email, send_mfa_email, send_sms_otp
from src.setup.activity_logger import log_activity, log_security_event
from typing import Optional
from pathlib import Path
import uuid
import re
from src.setup.rate_limit import check_rate_limit
from datetime import datetime, timedelta
from urllib.parse import urlparse
import hashlib
import secrets
import os
import logging

logger = logging.getLogger(__name__)

# Roles permitted via unauthenticated public self-registration.
# Privileged / reviewer / administrative roles MUST NEVER be self-assignable.
PUBLIC_REGISTRATION_ROLES = frozenset({"faculty", "non_teaching_staff", "staff"})
MAX_PROFILE_PICTURE_BYTES = 5 * 1024 * 1024  # 5 MB

router = APIRouter(prefix="/auth", tags=["Authentication"])

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class LoginResponse(BaseModel):
    mfa_required: bool = False
    mfa_token: Optional[str] = None
    token: Optional[str] = None
    profile: Optional[dict] = None

class VerifyMfaRequest(BaseModel):
    mfa_token: str
    code: str

async def _profile_dict(user: FacultyProfile, db: AsyncSession) -> dict:
    profile = {
        "email": user.email,
        "full_name": user.full_name,
        "appraisal_role": user.appraisal_role,
        "department": user.department,
        "school": user.school,
        "employee_id": user.employee_id,
        "designation": user.designation,
        "qualification": user.qualification,
        "teaching_experience": user.teaching_experience,
        "phone": user.phone,
        "avatar": user.avatar,
        "profile_picture_url": user.profile_picture_url,
        "reports_to_registrar": user.reports_to_registrar,
        "reporting_officer_email": user.reporting_officer_email,
        "registrar_email": user.registrar_email,
        "departments": [],
        "schools": [user.school] if user.school else [],
        "assigned_schools": [user.school] if user.school else []
    }

    if user.appraisal_role == "hod":
        from src.models.core import RoleAssignment, Department
        from uuid import UUID
        asg_res = await db.execute(
            select(RoleAssignment.scope_id)
            .where(
                RoleAssignment.user_id == user.id,
                RoleAssignment.role_type == "HOD",
                RoleAssignment.status == "active"
            )
        )
        assigned_dept_ids = []
        for sid in asg_res.scalars().all():
            try:
                if isinstance(sid, UUID):
                    assigned_dept_ids.append(sid)
                elif isinstance(sid, str):
                    assigned_dept_ids.append(UUID(sid))
            except Exception:
                pass
        
        if assigned_dept_ids:
            dept_res = await db.execute(
                select(Department.name)
                .where(
                    Department.id.in_(assigned_dept_ids),
                    Department.status == "active"
                )
            )
            profile["departments"] = dept_res.scalars().all()
            
        # Fallback to user's registered department if no active assignment is found
        if not profile["departments"] and user.department:
            profile["departments"] = [user.department]

    elif user.appraisal_role == "director":
        from src.models.core import RoleAssignment
        asg_res = await db.execute(
            select(RoleAssignment.scope_id)
            .where(
                RoleAssignment.user_id == user.id,
                RoleAssignment.role_type == "DIRECTOR",
                RoleAssignment.status == "active"
            )
        )
        assigned = asg_res.scalars().all()
        
        # Fallback to user's registered school if no active assignment is found
        if not assigned and user.school:
            assigned = [user.school]
        profile["schools"] = assigned
        profile["assigned_schools"] = assigned

    # Populate school appraisal form configuration
    if user.school:
        from src.models.core import School
        from src.setup.form_registry import resolve_school_form_fields
        from sqlalchemy import func
        sch_res = await db.execute(
            select(School)
            .where(func.lower(School.code) == user.school.lower())
            .order_by(School.active.desc(), School.updated_at.desc())
        )
        sch_obj = sch_res.scalars().first()
        if sch_obj:
            form_fields = resolve_school_form_fields(sch_obj)
            profile["default_form"] = form_fields["default_form"]
            profile["form_variant"] = form_fields["form_variant"]
            profile["form_type"] = form_fields["form_type"]
            profile["form_label"] = form_fields["form_label"]
        else:
            profile["default_form"] = "standard"
            profile["form_variant"] = "standard"
            profile["form_type"] = "FORM_A"
            profile["form_label"] = "Standard Appraisal"
    else:
        profile["default_form"] = "standard"
        profile["form_variant"] = "standard"
        profile["form_type"] = "FORM_A"
        profile["form_label"] = "Standard Appraisal"

    return profile


@router.post("/login", response_model=LoginResponse)
async def login(data: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    # Reload env vars dynamically on each request to pick up admin config changes immediately
    load_dotenv(override=True)
    
    await check_rate_limit(f"login:{data.email.lower()}", max_requests=5, window_seconds=60)

    clean_login_email = data.email.strip().lower()
    user = await get_faculty_by_email(db, data.email)
    if not user or not verify_password(data.password, user.password_hash):
        await log_security_event(
            type="login_failed",
            title="Login Failed" if user else "Login Failed (Unregistered)",
            detail=f"Invalid password attempt for {clean_login_email}" if user else f"Failed login attempt for unregistered email {clean_login_email}",
            actor_email=clean_login_email,
            meta={"email": clean_login_email, "statusCode": 401, "endpoint": "/api/v1/auth/login"},
            request=request,
        )
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if not user.is_active:
        await log_security_event(
            type="login_failed",
            title="Login Blocked (Inactive Account)",
            detail=f"Inactive account {user.full_name} ({user.email}) attempted to sign in",
            actor_email=user.email,
            meta={"email": user.email, "role": user.appraisal_role, "statusCode": 403, "endpoint": "/api/v1/auth/login"},
            request=request,
        )
        raise HTTPException(
            status_code=403,
            detail="Account is inactive. Please contact administrator."
        )

    if not user.is_verified:
        await log_security_event(
            type="login_failed",
            title="Login Blocked (Unverified Email)",
            detail=f"Unverified account {user.full_name} ({user.email}) attempted to sign in",
            actor_email=user.email,
            meta={"email": user.email, "role": user.appraisal_role, "statusCode": 403, "endpoint": "/api/v1/auth/login"},
            request=request,
        )
        raise HTTPException(
            status_code=403,
            detail="Please verify your email address before logging in."
        )

    mfa_enabled = os.getenv("MFA_ENABLED", "true").lower() == "true"
    if os.getenv("TWO_FACTOR_AUTH") is not None:
        mfa_enabled = os.getenv("TWO_FACTOR_AUTH").lower() == "true"

    if mfa_enabled:
        mfa_token = secrets.token_urlsafe(32)
        is_test = os.getenv("ENV") != "production" and data.email.lower().startswith("test")
        otp_code = "000000" if is_test else f"{secrets.randbelow(1000000):06d}"
        
        mfa_entry = MfaOtp(
            id=uuid.uuid4(),
            email=user.email,
            mfa_token=mfa_token,
            otp_code=otp_code,
            used=False,
            expires_at=datetime.utcnow() + timedelta(minutes=5)
        )
        db.add(mfa_entry)
        await db.commit()
        
        if not is_test:
            # Send to email
            try:
                await send_mfa_email(user.email, otp_code)
            except Exception as e:
                logger.error(f"Failed to send MFA email to {user.email}: {e}")
            
            # Send to phone (SMS) if available
            if user.phone:
                try:
                    await send_sms_otp(user.phone, otp_code)
                except Exception as e:
                    logger.error(f"Failed to send MFA SMS to {user.phone}: {e}")
                    
        return {
            "mfa_required": True,
            "mfa_token": mfa_token
        }

    profile_data = await _profile_dict(user, db)

    # Bypassed/disabled MFA
    token = create_access_token({
        "sub": str(user.id),
        "email": user.email,
        "appraisal_role": user.appraisal_role,
        "department": user.department,
        "school": user.school,
        "schools": profile_data.get("schools", []),
        "assigned_schools": profile_data.get("assigned_schools", []),
        "departments": profile_data.get("departments", []),
    })

    is_admin_role = user.appraisal_role in ("admin", "super_admin")
    await log_activity(
        type="admin_login" if is_admin_role else "login",
        title="Admin Login" if is_admin_role else "User Login",
        detail=f"{user.full_name} ({user.appraisal_role}) logged in",
        actor_email=user.email,
        target_email=user.email,
        category="admin" if is_admin_role else "faculty",
        meta={"email": user.email, "role": user.appraisal_role, "school": user.school},
        request=request,
    )

    return {
        "mfa_required": False,
        "token": token,
        "profile": profile_data
    }

@router.post("/verify-mfa", response_model=LoginResponse)
async def verify_mfa(data: VerifyMfaRequest, request: Request, db: AsyncSession = Depends(get_db)):
    await check_rate_limit(f"mfa:{data.mfa_token}", max_requests=10, window_seconds=60)
    
    result = await db.execute(
        select(MfaOtp).where(
            MfaOtp.mfa_token == data.mfa_token,
            MfaOtp.used == False,
            MfaOtp.expires_at > datetime.utcnow()
        )
    )
    mfa_entry = result.scalar_one_or_none()
    
    if not mfa_entry:
        await log_security_event(
            type="mfa_failed",
            title="MFA Verification Failed (Expired/Invalid)",
            detail="Invalid, expired, or already used MFA verification token submitted",
            meta={"statusCode": 400, "endpoint": "/api/v1/auth/verify-mfa"},
            request=request,
        )
        raise HTTPException(status_code=400, detail="Invalid, expired, or already used verification code")
        
    if mfa_entry.otp_code != data.code.strip():
        await log_security_event(
            type="mfa_failed",
            title="MFA Verification Failed (Wrong OTP)",
            detail=f"Incorrect 6-digit MFA code entered for {mfa_entry.email}",
            actor_email=mfa_entry.email,
            meta={"email": mfa_entry.email, "statusCode": 400, "endpoint": "/api/v1/auth/verify-mfa"},
            request=request,
        )
        raise HTTPException(status_code=400, detail="Incorrect verification code")
        
    mfa_entry.used = True
    
    user = await get_faculty_by_email(db, mfa_entry.email)
    if not user:
        raise HTTPException(status_code=400, detail="User not found")
        
    await db.commit()
    
    profile_data = await _profile_dict(user, db)

    token = create_access_token({
        "sub": str(user.id),
        "email": user.email,
        "appraisal_role": user.appraisal_role,
        "department": user.department,
        "school": user.school,
        "schools": profile_data.get("schools", []),
        "assigned_schools": profile_data.get("assigned_schools", []),
        "departments": profile_data.get("departments", []),
    })
    
    is_admin_role = user.appraisal_role in ("admin", "super_admin")
    await log_activity(
        type="admin_login" if is_admin_role else "login",
        title="Admin Login (MFA)" if is_admin_role else "User Login (MFA)",
        detail=f"{user.full_name} ({user.appraisal_role}) logged in (MFA verified)",
        actor_email=user.email,
        target_email=user.email,
        category="admin" if is_admin_role else "faculty",
        meta={"email": user.email, "role": user.appraisal_role, "school": user.school},
        request=request,
    )

    return {
        "mfa_required": False,
        "token": token,
        "profile": profile_data
    }

@router.post("/register")
async def register(
    data: FacultyProfileCreate,
    request: Request,
    authorization: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    load_dotenv(override=True)
    client_ip = request.client.host if request.client else "unknown"
    await check_rate_limit(f"register:{client_ip}", max_requests=10, window_seconds=300)

    clean_email = data.email.strip().lower()
    requested_role = normalize_role(data.appraisal_role or "faculty")

    # Determine whether an authenticated privileged user is creating this account
    # (e.g. a Director creating an HOD via CreateHodForm).
    created_by_privileged = False
    if authorization:
        caller = await get_current_user(authorization=authorization, db=db)
        caller_roles = set(caller.roles)
        if caller_roles & {"super_admin", "developer"}:
            if requested_role in {"developer"} and "developer" not in caller_roles:
                raise HTTPException(status_code=403, detail="Not authorized to create this role.")
            created_by_privileged = True
        elif "admin" in caller_roles:
            if requested_role in {"super_admin", "developer", "admin"}:
                raise HTTPException(status_code=403, detail="Not authorized to create administrative roles.")
            created_by_privileged = True
        elif caller_roles & {"director", "dean", "vc"}:
            if requested_role != "hod" and requested_role not in PUBLIC_REGISTRATION_ROLES:
                raise HTTPException(
                    status_code=403,
                    detail="You are only authorized to create HOD or faculty accounts."
                )
            if "director" in caller_roles and not (caller_roles & {"dean", "vc"}):
                req_school = normalize_school(data.school)
                dir_schools = {normalize_school(s) for s in (caller.assigned_schools or []) if s}
                if req_school and dir_schools and req_school not in dir_schools:
                    raise HTTPException(
                        status_code=403,
                        detail="Directors can only create accounts within their assigned school."
                    )
            created_by_privileged = True
        else:
            if requested_role not in PUBLIC_REGISTRATION_ROLES:
                raise HTTPException(
                    status_code=403,
                    detail="Self-registration is only permitted for faculty and non-teaching staff accounts."
                )
    else:
        if os.getenv("ALLOW_REGISTRATIONS", "true").lower() == "false":
            raise HTTPException(
                status_code=403,
                detail="Public registration is currently disabled. Please contact your administrator."
            )
        if requested_role not in PUBLIC_REGISTRATION_ROLES:
            raise HTTPException(
                status_code=403,
                detail="Self-registration is only permitted for faculty and non-teaching staff accounts."
            )

    existing = await get_faculty_by_email(db, clean_email)
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")

    new_user = FacultyProfile(
        email=clean_email,
        password_hash=get_password_hash(data.password),
        full_name=data.full_name,
        appraisal_role=requested_role,
        school=data.school,
        department=data.department,
        designation=data.designation,
        employee_id=data.employee_id,
        phone=data.phone,
        qualification=data.qualification,
        teaching_experience=data.teaching_experience,
        is_verified=created_by_privileged,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    if not created_by_privileged:
        verify_token = create_access_token(
            {"sub": str(new_user.id), "email": new_user.email, "purpose": "email_verification"},
            expires_delta=timedelta(hours=24),
        )
        try:
            await send_verification_email(new_user.email, verify_token)
        except Exception as e:
            logger.error(f"Failed to send verification email to {new_user.email}: {e}")

    return {
        "message": "Account created successfully." if created_by_privileged else "Registration successful. Please check your email to verify your account.",
        "email": new_user.email
    }

@router.get("/verify-email")
async def verify_email(token: str, db: AsyncSession = Depends(get_db)):
    frontend_login_url = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/") + "/login"
    try:
        logger.info("Email verification attempt started.")
        payload = decode_access_token(token)
        if payload.get("purpose") != "email_verification":
            logger.warning("Email verification failed: Invalid token purpose.")
            return RedirectResponse(url=f"{frontend_login_url}?error=invalid_token")
        email = payload.get("email")
        if not email:
            logger.warning("Email verification failed: No email in token.")
            return RedirectResponse(url=f"{frontend_login_url}?error=invalid_token")

        user = await get_faculty_by_email(db, email)
        if not user:
            logger.warning(f"Email verification failed: User {email} not found.")
            return RedirectResponse(url=f"{frontend_login_url}?error=user_not_found")

        if not user.is_verified:
            user.is_verified = True
            await db.commit()
            logger.info(f"Email verification successful for {email}.")
        else:
            logger.info(f"Email already verified for {email}.")

        return RedirectResponse(url=f"{frontend_login_url}?verified=true")
    except Exception as e:
        logger.error(f"Email verification exception: {str(e)}")
        return RedirectResponse(url=f"{frontend_login_url}?error=verification_failed")

@router.get("/me")
async def get_me(current_user: CurrentUser, db: AsyncSession = Depends(get_db)):
    user = await get_faculty_by_email(db, current_user.email)
    if not user:
        raise HTTPException(status_code=404, detail="User profile not found")
    return await _profile_dict(user, db)

@router.put("/me")
async def update_me(data: FacultyProfileUpdate, current_user: CurrentUser, db: AsyncSession = Depends(get_db)):
    user = await get_faculty_by_email(db, current_user.email)
    if not user:
        raise HTTPException(status_code=404, detail="User profile not found")
    if data.full_name is not None: user.full_name = data.full_name
    if data.employee_id is not None: user.employee_id = data.employee_id
    if data.qualification is not None: user.qualification = data.qualification
    if data.teaching_experience is not None: user.teaching_experience = data.teaching_experience
    if data.department is not None: user.department = data.department
    if data.school is not None: user.school = data.school
    if data.designation is not None: user.designation = data.designation
    if data.phone is not None: user.phone = data.phone
    if data.avatar is not None: user.avatar = data.avatar
    if "profile_picture_url" in data.model_fields_set:
        if data.profile_picture_url is None or (isinstance(data.profile_picture_url, str) and data.profile_picture_url.strip() == ""):
            user.profile_picture_url = None
        else:
            user.profile_picture_url = data.profile_picture_url
 
    await db.commit()
    await db.refresh(user)
    return await _profile_dict(user, db)

@router.post("/me/profile-picture")
async def upload_profile_picture(
    current_user: CurrentUser,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db)
):
    raw_name = os.path.basename((file.filename or "profile.png").replace("\\", "/"))
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).lstrip(".")
    if not safe_name:
        safe_name = "profile.png"
    ext = os.path.splitext(safe_name.lower())[1].lstrip(".")
    if ext not in ["jpg", "jpeg", "png", "webp"]:
        raise HTTPException(
            status_code=400,
            detail="Invalid file type. Allowed formats: jpg, jpeg, png, webp"
        )
    
    import aiofiles
    import hashlib
    
    # Read bytes with size limit
    raw_bytes = await file.read()
    if len(raw_bytes) > MAX_PROFILE_PICTURE_BYTES:
        raise HTTPException(
            status_code=400,
            detail="Profile picture exceeds maximum allowed size of 5 MB."
        )
    content_hash = hashlib.sha256(raw_bytes).hexdigest()
    content_type = file.content_type or f"image/{ext}"
    
    # Get storage config
    use_local_storage = os.getenv("USE_LOCAL_STORAGE", "false").replace('"', '').replace("'", "").lower() == "true"
    local_storage_dir = os.getenv("LOCAL_STORAGE_DIR", "./uploads")
    gcp_bucket_name = os.getenv("GCP_STORAGE_BUCKET")
    gcp_project_id = os.getenv("GCP_PROJECT_ID")
    
    object_key = f"profile_pictures/{content_hash}_{safe_name}"
    
    if use_local_storage or not gcp_bucket_name:
        # Local storage fallback with strict path containment
        base_dir = Path(local_storage_dir).resolve()
        target_dir = (base_dir / "profile_pictures").resolve()
        if not target_dir.is_relative_to(base_dir):
            raise HTTPException(status_code=400, detail="Invalid storage path.")
        os.makedirs(target_dir, exist_ok=True)
        local_path = (target_dir / f"{content_hash}_{safe_name}").resolve()
        if not local_path.is_relative_to(target_dir):
            raise HTTPException(status_code=400, detail="Invalid file path.")
        if not local_path.exists():
            async with aiofiles.open(local_path, "wb") as fh:
                await fh.write(raw_bytes)
        file_url = f"/api/v1/upload/view/profile_pictures/{content_hash}_{safe_name}"
    else:
        # GCS upload
        import asyncio
        from google.cloud import storage
        
        def _gcs_upsert_local(object_key: str, file_bytes: bytes, content_type: str) -> str:
            client = storage.Client(project=gcp_project_id)
            bucket = client.bucket(gcp_bucket_name)
            blob = bucket.blob(object_key)
            if not blob.exists():
                blob.upload_from_string(file_bytes, content_type=content_type)
            return blob.public_url

        try:
            await asyncio.to_thread(_gcs_upsert_local, object_key, raw_bytes, content_type)
            file_url = f"/api/v1/upload/view/{object_key}"
        except Exception as exc:
            logger.error(f"GCS profile picture upload failed: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Storage upload failed: {str(exc)}"
            )

    # Persist the profile picture URL on the user profile
    user = await get_faculty_by_email(db, current_user.email)
    user.profile_picture_url = file_url
    await db.commit()
    await db.refresh(user)
    
    return {"profile_picture_url": file_url}

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

@router.post("/change-password")
async def change_password(data: ChangePasswordRequest, request: Request, current_user: CurrentUser, db: AsyncSession = Depends(get_db)):
    user = await get_faculty_by_email(db, current_user.email)
    if not verify_password(data.current_password, user.password_hash):
        await log_security_event(
            type="login_failed",
            title="Password Change Failed",
            detail=f"{user.full_name} ({user.email}) entered incorrect current password",
            actor_email=user.email,
            meta={"email": user.email, "endpoint": "/api/v1/auth/change-password"},
            request=request,
        )
        raise HTTPException(status_code=400, detail="Incorrect current password")

    user.password_hash = get_password_hash(data.new_password)
    await db.commit()
    await log_security_event(
        type="password_changed",
        title="Password Changed",
        detail=f"{user.full_name} ({user.email}) changed their account password",
        actor_email=user.email,
        meta={"email": user.email, "role": user.appraisal_role},
        request=request,
    )
    return {"message": "Password changed successfully"}

@router.post("/forgot-password")
async def forgot_password(request: Request, data: dict, db: AsyncSession = Depends(get_db)):
    email = data.get("email", "").strip().lower()
    await check_rate_limit(f"forgot:{email or request.client.host}", max_requests=5, window_seconds=60)
    # Always return 200 — no email enumeration
    if not email:
        return {"message": "If that email is registered, a reset link has been sent."}

    user = await get_faculty_by_email(db, email)
    if user:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        expires_at = datetime.utcnow() + timedelta(hours=1)

        db.add(PasswordResetToken(email=email, token_hash=token_hash, expires_at=expires_at))
        await db.commit()

        await log_activity(
            db,
            type="forgot_password",
            title="Forgot Password Request",
            detail=f"{user.full_name} ({user.email}) requested a password reset link",
            meta={"email": user.email, "school": user.school}
        )

        redirect_url = data.get("redirect_url", "").strip().rstrip("/")
        if redirect_url:
            allowed_hosts = [
                urlparse(os.getenv("FRONTEND_URL", "http://localhost:5173")).netloc,
                urlparse(os.getenv("APP_URL", "http://localhost:8000")).netloc,
                "pbas.dypiu.ac.in",
                "localhost:3000",
                "localhost:5173",
                "localhost:5174",
                "127.0.0.1:3000"
            ]
            cors_env = os.getenv("CORS_ALLOWED_ORIGINS")
            if cors_env:
                for url in cors_env.split(","):
                    parsed_env = urlparse(url.strip())
                    if parsed_env.netloc:
                        allowed_hosts.append(parsed_env.netloc)
            
            if urlparse(redirect_url).netloc not in allowed_hosts:
                redirect_url = ""
        if not redirect_url:
            redirect_url = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
        
        if not redirect_url.endswith("/reset-password"):
            redirect_url = f"{redirect_url}/reset-password"
 
        reset_url = f"{redirect_url}?token={raw_token}"
        try:
            sent = await send_reset_email(email, reset_url)
            if not sent:
                logger.warning(f"send_reset_email returned False for {email}. Check server email configuration.")
        except Exception as e:
            logger.error(f"Failed to send reset email to {email}: {e}")
    else:
        await log_activity(
            db,
            type="forgot_password",
            title="Forgot Password Request (Unregistered)",
            detail=f"Password reset link requested for unregistered email: {email}",
            meta={"email": email}
        )

    return {"message": "If that email is registered, a reset link has been sent."}

@router.post("/reset-password")
async def reset_password(data: dict, request: Request, db: AsyncSession = Depends(get_db)):
    raw_token = data.get("token", "")
    new_password = data.get("new_password", "")

    if not raw_token or not new_password:
        raise HTTPException(status_code=400, detail="Token and new_password are required")

    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    result = await db.execute(
        select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used == False,
            PasswordResetToken.expires_at > datetime.utcnow()
        )
    )
    reset_token = result.scalar_one_or_none()

    if not reset_token:
        raise HTTPException(status_code=400, detail="Invalid, expired, or already used reset token")

    user = await get_faculty_by_email(db, reset_token.email)
    if not user:
        raise HTTPException(status_code=400, detail="User not found")

    user.password_hash = get_password_hash(new_password)
    reset_token.used = True
    await db.commit()
    await log_security_event(
        type="password_reset",
        title="Password Reset Completed",
        detail=f"{user.full_name} ({user.email}) completed password reset via token",
        actor_email=user.email,
        meta={"email": user.email, "role": user.appraisal_role},
        request=request,
    )
    return {"message": "Password reset successfully."}
