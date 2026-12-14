import asyncio
import hashlib
import io
import os
import re
import logging
from pathlib import Path

import aiofiles
from fastapi import APIRouter, File, Form, UploadFile, HTTPException, Request, Depends
from fastapi.responses import RedirectResponse, FileResponse
try:
    from google.cloud import storage
except ImportError:
    storage = None

from src.setup.dependencies import CurrentUser
from src.setup.errors import AppError
from sqlalchemy.ext.asyncio import AsyncSession
from src.setup.database import get_db
from sqlalchemy import select
from src.models.core import AppraisalConfig

router = APIRouter(tags=["Upload"])
logger = logging.getLogger("src.upload")

GCP_BUCKET_NAME = os.getenv("GCP_STORAGE_BUCKET")
GCP_PROJECT_ID  = os.getenv("GCP_PROJECT_ID")
LOCAL_STORAGE_DIR = os.getenv("LOCAL_STORAGE_DIR", "./uploads")

# Strict allowlist of document/image extensions permitted for appraisal evidence uploads.
ALLOWED_UPLOAD_EXTENSIONS = frozenset({
    ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".txt",
})
SAFE_INLINE_EXTENSIONS = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif"})
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9@._-]+$")


def _sanitize_filename(filename: str | None) -> tuple[str, str]:
    """Return (safe_filename, lowercase_ext) or raise 400 if invalid/disallowed."""
    raw = os.path.basename((filename or "").replace("\\", "/")).strip()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw).lstrip(".")
    if not safe:
        raise HTTPException(status_code=400, detail="Invalid filename.")
    ext = os.path.splitext(safe.lower())[1]
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File type '{ext or 'unknown'}' is not allowed. Permitted formats: PDF, images (JPG/PNG/WebP/GIF), Office documents, CSV, TXT.",
        )
    return safe, ext


def _sanitize_folder(folder: str) -> str:
    """Validate and normalize a relative subfolder path, rejecting any traversal."""
    cleaned = folder.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or ".." in cleaned:
        raise HTTPException(status_code=400, detail="Invalid folder path.")
    segments = [seg for seg in cleaned.split("/") if seg]
    if not segments:
        raise HTTPException(status_code=400, detail="Invalid folder path.")
    for seg in segments:
        if seg in (".", "..") or not _SAFE_SEGMENT_RE.match(seg):
            raise HTTPException(status_code=400, detail="Invalid folder path.")
    return "/".join(segments)


# ── PDF optimisation ──────────────────────────────────────────────────────────

def _optimize_pdf(data: bytes) -> bytes:
    """
    Losslessly reduce a PDF's byte size using pikepdf.
    Falls back to the original bytes if pikepdf raises (e.g. encrypted PDF).
    """
    try:
        import pikepdf
        with pikepdf.open(io.BytesIO(data)) as pdf:
            out = io.BytesIO()
            pdf.save(
                out,
                compress_streams=True,
                recompress_streams=True,
                normalize_content=True,
                linearize=True,
            )
            return out.getvalue()
    except Exception:
        return data


# ── GCS helper (sync — called via asyncio.to_thread) ─────────────────────────

def _gcs_upsert(object_key: str, file_bytes: bytes, content_type: str) -> str:
    """
    Upload to GCS only when the object does not already exist.
    Returns the public URL in both cases (dedup or fresh upload).
    """
    client = storage.Client(project=GCP_PROJECT_ID)
    bucket = client.bucket(GCP_BUCKET_NAME)
    blob   = bucket.blob(object_key)
    if not blob.exists():
        blob.upload_from_string(file_bytes, content_type=content_type)
    return blob.public_url


# ── Upload endpoint ───────────────────────────────────────────────────────────

@router.post("/upload")
async def upload_file(
    current_user: CurrentUser,
    request: Request = None,
    file: UploadFile = File(...),
    folder: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
):
    content_type = file.content_type or "application/octet-stream"
    logger.info(f"[DEBUG UPLOAD] Starting upload for file: {file.filename}, type: {content_type}, folder: {folder}")
    logger.info(f"[DEBUG UPLOAD] USE_LOCAL_STORAGE: {os.getenv('USE_LOCAL_STORAGE')}, LOCAL_STORAGE_DIR: {LOCAL_STORAGE_DIR}")

    raw_bytes = await file.read()
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail="File size exceeds the maximum allowed limit of 25 MB.",
        )
    safe_name, _ext = _sanitize_filename(file.filename)
    safe_folder = _sanitize_folder(folder) if folder else None

    # Losslessly optimise PDFs before hashing so the stored file is always
    # the smallest valid representation of the same content.
    if content_type == "application/pdf" and _ext == ".pdf":
        file_bytes = await asyncio.to_thread(_optimize_pdf, raw_bytes)
    else:
        file_bytes = raw_bytes

    # SHA-256 of the (possibly optimised) bytes is the deduplication key.
    # Two uploads of identical content → identical hash → same GCS object key
    # → no second write, same URL returned.
    content_hash = hashlib.sha256(file_bytes).hexdigest()

    # Query active/open academic year from database to partition uploads
    active_year = "2025-2026"
    try:
        active_res = await db.execute(
            select(AppraisalConfig.academic_year).where(AppraisalConfig.is_open == True).limit(1)
        )
        found_year = active_res.scalar_one_or_none()
        if found_year:
            active_year = found_year
    except Exception as e:
        logger.error(f"[DEBUG UPLOAD] Error querying active academic year for upload: {e}")

    safe_year = _sanitize_folder(str(active_year))
    safe_email = _sanitize_folder(current_user.email.strip().lower())

    if safe_folder:
        object_key = f"{safe_year}/{safe_folder}/{content_hash}_{safe_name}"
    else:
        object_key = f"{safe_year}/faculty/{safe_email}/{content_hash}_{safe_name}"

    if request:
        app_url = str(request.base_url).rstrip("/")
    else:
        app_url = os.getenv("APP_URL", "").rstrip("/")

    # ── Local storage fallback ────────────────────────────────────────────────
    if os.getenv("USE_LOCAL_STORAGE", "false").replace('"', '').replace("'", "").lower() == "true":
        if safe_folder:
            base_dir = f"{safe_year}/{safe_folder}"
        else:
            base_dir = f"{safe_year}/faculty/{safe_email}"
        storage_root = Path(os.getenv("LOCAL_STORAGE_DIR", LOCAL_STORAGE_DIR)).resolve()
        target_dir = (storage_root / base_dir).resolve()
        local_path = (target_dir / f"{content_hash}_{safe_name}").resolve()
        if not target_dir.is_relative_to(storage_root) or not local_path.is_relative_to(storage_root):
            raise HTTPException(status_code=400, detail="Invalid upload path.")
        logger.info(f"[DEBUG UPLOAD] Creating directory: {target_dir}")
        os.makedirs(target_dir, exist_ok=True)
        logger.info(f"[DEBUG UPLOAD] Saving file to local path: {local_path}")
        deduped = local_path.exists()
        logger.info(f"[DEBUG UPLOAD] File already exists (deduped): {deduped}")
        if not deduped:
            async with aiofiles.open(local_path, "wb") as fh:
                await fh.write(file_bytes)
            logger.info(f"[DEBUG UPLOAD] File write completed successfully to {local_path}")
        rel = os.path.relpath(str(local_path), str(storage_root)).replace("\\", "/")
        file_url = f"/api/v1/upload/view/{rel}"
        logger.info(f"[DEBUG UPLOAD] Returning local file URL: {file_url}")
        from src.setup.activity_logger import log_activity
        await log_activity(
            type="document_uploaded",
            title="Supporting Document Uploaded",
            detail=f"{current_user.email} uploaded '{safe_name}' ({round(len(file_bytes) / 1024, 1)} KB)",
            actor_email=current_user.email,
            target_email=current_user.email,
            category="faculty",
            academic_year=str(active_year),
            meta={"email": current_user.email, "file_name": safe_name, "content_type": content_type},
            request=request,
        )
        return {
            "url":      file_url,
            "publicId": rel,
            "name":     safe_name,
            "type":     content_type,
            "deduped":  deduped,
        }

    # ── Mock (no GCP configured) ──────────────────────────────────────────────
    if not GCP_BUCKET_NAME:
        file_url = f"/api/v1/upload/view/{object_key}"
        logger.info(f"[DEBUG UPLOAD] Mocking upload. Returning: {file_url}")
        return {
            "url":      file_url,
            "publicId": object_key,
            "name":     file.filename,
            "type":     content_type,
            "deduped":  False,
        }

    # ── GCS ───────────────────────────────────────────────────────────────────
    try:
        await asyncio.to_thread(
            _gcs_upsert, object_key, file_bytes, content_type
        )
        file_url = f"/api/v1/upload/view/{object_key}"
        logger.info(f"[DEBUG UPLOAD] GCS upload successful. Returning: {file_url}")
        from src.setup.activity_logger import log_activity
        await log_activity(
            type="document_uploaded",
            title="Supporting Document Uploaded",
            detail=f"{current_user.email} uploaded '{safe_name}' ({round(len(file_bytes) / 1024, 1)} KB)",
            actor_email=current_user.email,
            target_email=current_user.email,
            category="faculty",
            academic_year=str(active_year),
            meta={"email": current_user.email, "file_name": safe_name, "content_type": content_type},
            request=request,
        )
        return {
            "url":      file_url,
            "publicId": object_key,
            "name":     file.filename,
            "type":     content_type,
        }
    except Exception as exc:
        logger.error(f"[DEBUG UPLOAD] GCS upload failed: {exc}")
        raise AppError(
            "Your file could not be uploaded. Please try again.",
            detail=f"GCS upload failed: {type(exc).__name__}: {exc}",
            status_code=500,
        )


# ── View/Download proxy endpoint ──────────────────────────────────────────────

@router.get("/upload/view/{path:path}")
async def view_file(path: str):
    """
    Serve file from local storage or redirect to GCP Storage bucket.
    This hides bucket details and works dynamically in any environment.
    """
    if not path or ".." in path or "\\" in path or path.startswith("/"):
        raise HTTPException(status_code=403, detail="Forbidden.")

    use_local = os.getenv("USE_LOCAL_STORAGE", "false").replace('"', '').replace("'", "").lower() == "true"
    logger.info(f"[DEBUG VIEW] Requested view path: {path}")
    if use_local or not GCP_BUCKET_NAME:
        storage_root = Path(os.getenv("LOCAL_STORAGE_DIR", LOCAL_STORAGE_DIR)).resolve()
        target_path = (storage_root / path).resolve()
        # Security check BEFORE existence check to prevent path traversal & filesystem probing
        if not target_path.is_relative_to(storage_root):
            raise HTTPException(
                status_code=403,
                detail="Forbidden."
            )
        if not target_path.is_file():
            raise HTTPException(
                status_code=404,
                detail="File not found."
            )
        ext = target_path.suffix.lower()
        headers = {"X-Content-Type-Options": "nosniff"}
        logger.info(f"[DEBUG VIEW] Serving file via FileResponse: {target_path}")
        if ext in SAFE_INLINE_EXTENSIONS:
            return FileResponse(str(target_path), headers=headers)
        # Force attachment download with neutral MIME type for non-PDF/image files to prevent XSS
        return FileResponse(
            str(target_path),
            filename=target_path.name,
            media_type="application/octet-stream",
            content_disposition_type="attachment",
            headers=headers,
        )
    else:
        # Redirect to GCP Storage public URL
        gcs_url = f"https://storage.googleapis.com/{GCP_BUCKET_NAME}/{path}"
        logger.info(f"[DEBUG VIEW] Redirecting to GCS: {gcs_url}")
        return RedirectResponse(url=gcs_url)
