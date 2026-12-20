"""
Automated Research & Proof Document Verification Engine (`Faculty_appraisal`).

Verifies BOTH:
  1. The metadata entered by the faculty (title, journal/publisher, DOI/ISSN/ISBN, year, author)
  2. The uploaded proof attachment (PDF/DOCX/TXT text extraction + image presence check)
against official, free, zero-CAPTCHA scholarly registries:
  - Crossref REST API (`https://api.crossref.org/works`)
  - OpenAlex API (`https://api.openalex.org/works`)

Security & Reliability Guarantees:
  - 100% SSRF-proof: ONLY queries hardcoded HTTPS endpoints (`api.crossref.org`, `api.openalex.org`).
    Never fetches arbitrary URLs typed by faculty.
  - Strict path containment when reading uploaded local attachments (`resolve().is_relative_to(base_dir)`).
  - Never scrapes Google Scholar and never attempts to bypass anti-bot/CAPTCHA checks.
  - Fully deterministic 0–100% transparent confidence score with itemized check breakdown.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import logging
import os
from pathlib import Path
import re
from typing import Any, Optional
from urllib.parse import quote

import httpx

logger = logging.getLogger("src.research_verifier")

CROSSREF_BASE = "https://api.crossref.org/works"
OPENALEX_BASE = "https://api.openalex.org/works"
REGISTRY_TIMEOUT_SECONDS = 8.0
REGISTRY_HEADERS = {
    "User-Agent": "PBAS-ResearchVerifier/1.0 (Academic Appraisal Verification; mailto:admin@dypiu.ac.in)",
    "Accept": "application/json",
}

SCHOLARLY_ENTRY_TYPES = frozenset({"journal", "book", "conference"})
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
TEXT_EXTRACTABLE_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md", ".csv"})

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b", re.IGNORECASE)
_ISSN_RE = re.compile(r"\b(\d{4}[-\s]?\d{3}[\dXx])\b")
_ISBN_RE = re.compile(r"\b((?:97[89][-\s]?)?\d{1,5}[-\s]?\d{1,7}[-\s]?\d{1,7}[-\s]?[\dXx])\b")
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "using", "based", "study",
    "analysis", "approach", "system", "model", "into", "over", "under", "between",
    "through", "during", "about", "paper", "journal", "international", "conference",
    "proceedings", "vol", "issue", "page", "pages", "pdf", "docx", "proof",
})
_HONORIFICS = frozenset({"dr", "prof", "mr", "mrs", "ms", "miss", "shri", "smt", "eng", "er"})


def _normalize_tokens(text: Optional[str]) -> set[str]:
    if not text:
        return set()
    words = re.findall(r"[a-z0-9]{3,}", str(text).lower())
    return {w for w in words if w not in _STOPWORDS}


def _token_overlap(source: Optional[str], haystack: Optional[str]) -> float:
    src = _normalize_tokens(source)
    if not src:
        return 0.0
    hay = _normalize_tokens(haystack)
    if not hay:
        return 0.0
    return len(src & hay) / len(src)


def _title_similarity(a: Optional[str], b: Optional[str]) -> float:
    ta = _normalize_tokens(a)
    tb = _normalize_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    jaccard = inter / union
    containment = inter / min(len(ta), len(tb))
    return round(0.55 * jaccard + 0.45 * containment, 3)


def _faculty_name_tokens(full_name: Optional[str], email: Optional[str]) -> list[str]:
    tokens: list[str] = []
    if full_name:
        for w in re.findall(r"[a-z]{3,}", full_name.lower()):
            if w not in _HONORIFICS and w not in tokens:
                tokens.append(w)
    if not tokens and email:
        local = email.split("@", 1)[0]
        for w in re.findall(r"[a-z]{3,}", local.lower()):
            if w not in _HONORIFICS and w not in tokens:
                tokens.append(w)
    return tokens


def _author_matches(faculty_name: Optional[str], faculty_email: Optional[str], text_or_authors: str) -> bool:
    hay = (text_or_authors or "").lower()
    if not hay:
        return False
    tokens = _faculty_name_tokens(faculty_name, faculty_email)
    if not tokens:
        return False
    # Surname (last token) is strongest signal; fall back to any significant token >= 4 chars
    surname = tokens[-1]
    if len(surname) >= 3 and re.search(rf"\b{re.escape(surname)}\b", hay):
        return True
    matched = sum(1 for t in tokens if len(t) >= 4 and re.search(rf"\b{re.escape(t)}\b", hay))
    return matched >= 1 and (len(tokens) == 1 or matched >= min(2, len(tokens)))


def extract_doi(*texts: Optional[str]) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        m = _DOI_RE.search(str(t))
        if m:
            return m.group(1).rstrip(".,;)]")
    return None


def extract_issn_or_isbn(*texts: Optional[str]) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        m = _ISSN_RE.search(str(t))
        if m:
            return re.sub(r"\s+", "-", m.group(1)).upper()
        m2 = _ISBN_RE.search(str(t))
        if m2 and len(re.sub(r"\D", "", m2.group(1))) in (10, 13):
            return m2.group(1).strip()
    return None


def _resolve_local_attachment_path(storage_path: Optional[str], file_url: Optional[str]) -> Optional[Path]:
    """Safely resolve a local uploaded proof file inside LOCAL_STORAGE_DIR (zero path traversal)."""
    base_dir = Path(os.getenv("LOCAL_STORAGE_DIR", "./uploads")).resolve()
    candidates: list[str] = []
    if storage_path:
        candidates.append(str(storage_path).strip())
    if file_url:
        u = str(file_url).strip()
        for marker in ("/api/v1/upload/view/", "/uploads/"):
            if marker in u:
                candidates.append(u.split(marker, 1)[1].split("?", 1)[0])
                break

    for raw in candidates:
        cleaned = raw.lstrip("/\\").replace("\\", "/")
        if not cleaned or ".." in cleaned:
            continue
        # Try relative to base_dir first, then literal relative path if already prefixed with uploads/
        for candidate_path in (base_dir / cleaned, Path(cleaned).resolve()):
            try:
                resolved = candidate_path.resolve()
                if resolved.is_relative_to(base_dir) and resolved.is_file():
                    return resolved
            except Exception:
                continue
    return None


def _extract_pdf_text_bytes(data: bytes) -> str:
    """Extract plain text from PDF bytes using pypdf -> pymupdf (fitz) -> PyPDF2 -> raw BT/Tj fallback."""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:15]).strip()[:30000]
    except ImportError:
        pass

    try:
        import pymupdf  # type: ignore

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return "\n".join(doc[i].get_text("text") for i in range(min(15, len(doc)))).strip()[:30000]
    except ImportError:
        pass

    try:
        import fitz  # type: ignore

        with fitz.open(stream=data, filetype="pdf") as doc:
            return "\n".join(doc[i].get_text("text") for i in range(min(15, len(doc)))).strip()[:30000]
    except ImportError:
        pass

    try:
        from PyPDF2 import PdfReader as LegacyPdfReader  # type: ignore

        reader = LegacyPdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:15]).strip()[:30000]
    except ImportError:
        pass

    # Pure-Python fallback for uncompressed/FlateDecode PDFs when optional PDF libs aren't installed locally
    import zlib

    chunks: list[str] = []
    for raw_stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL):
        candidates = [raw_stream]
        try:
            candidates.append(zlib.decompress(raw_stream))
        except Exception:
            pass
        for buf in candidates:
            if b"Tj" in buf or b"TJ" in buf:
                for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", buf):
                    try:
                        txt = lit.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
                        if txt.strip():
                            chunks.append(txt.strip())
                    except Exception:
                        continue
    return "\n".join(chunks).strip()[:30000]


def extract_attachment_evidence(
    *,
    file_name: Optional[str],
    storage_path: Optional[str],
    file_url: Optional[str],
    raw_bytes: Optional[bytes] = None,
) -> dict[str, Any]:
    """
    Read and extract text from an uploaded proof attachment safely.
    Returns structured status (`ok_text`, `ok_image`, `missing`, `unreadable`, `remote_only`).
    """
    if not file_name and not storage_path and not file_url and raw_bytes is None:
        return {"state": "missing", "text": "", "ext": "", "bytes_size": 0, "detail": "No proof attachment uploaded."}

    ext = os.path.splitext((file_name or storage_path or "").lower())[1]
    data: Optional[bytes] = raw_bytes
    if data is None:
        local_path = _resolve_local_attachment_path(storage_path, file_url)
        if local_path is not None:
            ext = ext or local_path.suffix.lower()
            try:
                data = local_path.read_bytes()
            except Exception as exc:
                return {"state": "unreadable", "text": "", "ext": ext, "bytes_size": 0, "detail": f"Could not read file: {type(exc).__name__}"}
        elif file_url and str(file_url).startswith(("http://", "https://")):
            # Do NOT fetch arbitrary external URLs (SSRF safety); mark as external proof link
            return {
                "state": "remote_only",
                "text": "",
                "ext": ext,
                "bytes_size": 0,
                "detail": "Proof is stored externally; automated text extraction skipped for SSRF safety.",
            }
        else:
            return {"state": "missing", "text": "", "ext": ext, "bytes_size": 0, "detail": "Uploaded proof file not found on server storage."}

    if not data or len(data) < 16:
        return {"state": "unreadable", "text": "", "ext": ext, "bytes_size": len(data or b""), "detail": "Uploaded proof file is empty."}

    if ext in IMAGE_EXTENSIONS:
        return {
            "state": "ok_image",
            "text": "",
            "ext": ext,
            "bytes_size": len(data),
            "detail": f"Valid image proof ({ext}, {round(len(data)/1024, 1)} KB) — reviewer should visually verify image contents.",
        }

    text_out = ""
    try:
        if ext == ".pdf":
            if not data[:8].startswith(b"%PDF"):
                return {"state": "unreadable", "text": "", "ext": ext, "bytes_size": len(data), "detail": "File has .pdf extension but invalid PDF header."}
            text_out = _extract_pdf_text_bytes(data)
        elif ext == ".docx":
            if not data[:4].startswith(b"PK\x03\x04"):
                return {"state": "unreadable", "text": "", "ext": ext, "bytes_size": len(data), "detail": "File has .docx extension but invalid DOCX archive."}
            from docx import Document
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for tbl in doc.tables:
                for row in tbl.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells if c.text.strip()))
            text_out = "\n".join(parts).strip()[:30000]
        elif ext in (".txt", ".md", ".csv"):
            text_out = data.decode("utf-8", errors="ignore").strip()[:30000]
        else:
            return {
                "state": "ok_binary",
                "text": "",
                "ext": ext,
                "bytes_size": len(data),
                "detail": f"Uploaded file ({ext or 'binary'}, {round(len(data)/1024, 1)} KB) requires manual inspection.",
            }
    except Exception as exc:
        return {"state": "unreadable", "text": "", "ext": ext, "bytes_size": len(data), "detail": f"Could not parse attachment text ({type(exc).__name__})."}

    if not text_out:
        return {
            "state": "ok_image",
            "text": "",
            "ext": ext,
            "bytes_size": len(data),
            "detail": f"Valid {ext} file ({round(len(data)/1024, 1)} KB) appears scanned/image-only — manual visual verification recommended.",
        }

    return {
        "state": "ok_text",
        "text": text_out,
        "ext": ext,
        "bytes_size": len(data),
        "detail": f"Extracted {len(text_out)} characters from {ext} proof attachment.",
    }


@dataclass
class RegistryMatch:
    source: str
    title: str
    authors: list[str] = field(default_factory=list)
    venue: str = ""
    year: Optional[int] = None
    doi: Optional[str] = None
    issn: list[str] = field(default_factory=list)
    publisher: str = ""
    url: Optional[str] = None
    title_similarity: float = 0.0
    exact_doi: bool = False


def _parse_crossref_item(item: dict[str, Any], query_title: str, exact_doi: bool = False) -> RegistryMatch:
    titles = item.get("title") or []
    cand_title = str(titles[0]) if titles else ""
    authors = []
    for a in item.get("author") or []:
        full = " ".join(x for x in [a.get("given"), a.get("family")] if x).strip()
        if full:
            authors.append(full)
    venues = item.get("container-title") or []
    venue = str(venues[0]) if venues else ""
    year = None
    for k in ("published-print", "published-online", "issued", "created"):
        parts = (item.get(k) or {}).get("date-parts") or []
        if parts and parts[0] and isinstance(parts[0][0], int):
            year = parts[0][0]
            break
    doi = str(item.get("DOI") or "").strip() or None
    url = f"https://doi.org/{doi}" if doi else (item.get("URL") or None)
    return RegistryMatch(
        source="crossref",
        title=cand_title,
        authors=authors[:12],
        venue=venue,
        year=year,
        doi=doi,
        issn=[str(x) for x in (item.get("ISSN") or [])[:4]],
        publisher=str(item.get("publisher") or ""),
        url=url,
        title_similarity=1.0 if (exact_doi and not query_title) else _title_similarity(query_title, cand_title),
        exact_doi=exact_doi,
    )


async def lookup_crossref(
    *,
    doi: Optional[str],
    title: Optional[str],
    author_name: Optional[str],
) -> tuple[Optional[RegistryMatch], Optional[str]]:
    """Query official Crossref REST API (SSRF-safe hardcoded domain)."""
    try:
        async with httpx.AsyncClient(timeout=REGISTRY_TIMEOUT_SECONDS, headers=REGISTRY_HEADERS) as client:
            if doi:
                r = await client.get(f"{CROSSREF_BASE}/{quote(doi, safe='')}")
                if r.status_code == 200:
                    msg = (r.json() or {}).get("message") or {}
                    if msg:
                        return _parse_crossref_item(msg, title or "", exact_doi=True), None
            if title and len(title.strip()) >= 8:
                params: dict[str, Any] = {"query.title": title.strip()[:250], "rows": 3}
                if author_name:
                    surname = _faculty_name_tokens(author_name, None)
                    if surname:
                        params["query.author"] = surname[-1]
                r = await client.get(CROSSREF_BASE, params=params)
                if r.status_code == 200:
                    items = ((r.json() or {}).get("message") or {}).get("items") or []
                    best: Optional[RegistryMatch] = None
                    for item in items:
                        cand = _parse_crossref_item(item, title, exact_doi=False)
                        if best is None or cand.title_similarity > best.title_similarity:
                            best = cand
                    if best and best.title_similarity >= 0.45:
                        return best, None
        return None, None
    except Exception as exc:
        logger.warning("Crossref lookup unavailable: %s", type(exc).__name__)
        return None, f"Crossref unreachable ({type(exc).__name__})"


def _parse_openalex_item(item: dict[str, Any], query_title: str, exact_doi: bool = False) -> RegistryMatch:
    cand_title = str(item.get("title") or item.get("display_name") or "")
    authors = []
    for auth in item.get("authorships") or []:
        nm = ((auth.get("author") or {}).get("display_name") or "").strip()
        if nm:
            authors.append(nm)
    loc = item.get("primary_location") or {}
    src = loc.get("source") or {}
    venue = str(src.get("display_name") or "")
    issn = [str(x) for x in (src.get("issn") or [])[:4]]
    raw_doi = str(item.get("doi") or "").strip()
    doi = raw_doi.replace("https://doi.org/", "").replace("http://doi.org/", "") or None
    year = item.get("publication_year") if isinstance(item.get("publication_year"), int) else None
    url = f"https://doi.org/{doi}" if doi else (item.get("id") or None)
    return RegistryMatch(
        source="openalex",
        title=cand_title,
        authors=authors[:12],
        venue=venue,
        year=year,
        doi=doi,
        issn=issn,
        publisher=str(src.get("host_organization_name") or ""),
        url=url,
        title_similarity=1.0 if (exact_doi and not query_title) else _title_similarity(query_title, cand_title),
        exact_doi=exact_doi,
    )


async def lookup_openalex(
    *,
    doi: Optional[str],
    title: Optional[str],
) -> tuple[Optional[RegistryMatch], Optional[str]]:
    """Query official OpenAlex API (free 250M+ scholarly works index, zero CAPTCHA)."""
    try:
        async with httpx.AsyncClient(timeout=REGISTRY_TIMEOUT_SECONDS, headers=REGISTRY_HEADERS) as client:
            if doi:
                r = await client.get(f"{OPENALEX_BASE}/https://doi.org/{quote(doi, safe='')}")
                if r.status_code == 200:
                    data = r.json() or {}
                    if data.get("id"):
                        return _parse_openalex_item(data, title or "", exact_doi=True), None
            if title and len(title.strip()) >= 8:
                r = await client.get(OPENALEX_BASE, params={"search": title.strip()[:250], "per-page": 3})
                if r.status_code == 200:
                    results = (r.json() or {}).get("results") or []
                    best: Optional[RegistryMatch] = None
                    for item in results:
                        cand = _parse_openalex_item(item, title, exact_doi=False)
                        if best is None or cand.title_similarity > best.title_similarity:
                            best = cand
                    if best and best.title_similarity >= 0.45:
                        return best, None
        return None, None
    except Exception as exc:
        logger.warning("OpenAlex lookup unavailable: %s", type(exc).__name__)
        return None, f"OpenAlex unreachable ({type(exc).__name__})"


async def verify_research_entry(
    *,
    entry_type: str,
    faculty_name: str,
    faculty_email: str,
    academic_year: str,
    title: Optional[str],
    venue_or_publisher: Optional[str],
    identifier: Optional[str],
    attachment_name: Optional[str] = None,
    attachment_storage_path: Optional[str] = None,
    attachment_file_url: Optional[str] = None,
    attachment_raw_bytes: Optional[bytes] = None,
    skip_external: bool = False,
) -> dict[str, Any]:
    """
    Run end-to-end automated verification of a faculty research/proof entry.
    Returns deterministic confidence_score (0..100), status, itemized checks, and registry match.
    """
    checks: list[dict[str, Any]] = []
    e_type = (entry_type or "journal").strip().lower()
    is_scholarly = e_type in SCHOLARLY_ENTRY_TYPES

    # 1. Inspect uploaded attachment first (so a DOI inside the PDF can also boost registry lookup!)
    att = extract_attachment_evidence(
        file_name=attachment_name,
        storage_path=attachment_storage_path,
        file_url=attachment_file_url,
        raw_bytes=attachment_raw_bytes,
    )
    att_text = att.get("text") or ""

    doi = extract_doi(identifier, title, att_text[:6000])
    issn_isbn = extract_issn_or_isbn(identifier, venue_or_publisher, att_text[:6000])

    # 2. Query official external scholarly registries for Journal / Book / Conference entries
    best_match: Optional[RegistryMatch] = None
    sources_matched: list[str] = []
    registry_errors: list[str] = []

    if is_scholarly and not skip_external and (doi or (title and len(title.strip()) >= 8)):
        cr_match, cr_err = await lookup_crossref(doi=doi, title=title, author_name=faculty_name)
        if cr_err:
            registry_errors.append(cr_err)
        if cr_match:
            sources_matched.append("crossref")
            best_match = cr_match

        oa_match, oa_err = await lookup_openalex(doi=doi, title=title)
        if oa_err:
            registry_errors.append(oa_err)
        if oa_match:
            sources_matched.append("openalex")
            if best_match is None or (oa_match.exact_doi and not best_match.exact_doi) or (
                oa_match.title_similarity > best_match.title_similarity
            ):
                best_match = oa_match

    # 3. Score Breakdown
    total_points = 0

    if is_scholarly:
        # --- A. Registry Checks (max 55 pts) ---
        if best_match is not None:
            if best_match.exact_doi and (not title or best_match.title_similarity >= 0.45):
                pts = 30
                detail = f"Confirmed via {best_match.source.title()} exact DOI ({best_match.doi}); title similarity {int(best_match.title_similarity * 100)}%."
            elif best_match.title_similarity >= 0.80:
                pts = 30
                detail = f"Strong match in {best_match.source.title()} ({int(best_match.title_similarity * 100)}% title match)."
            elif best_match.title_similarity >= 0.60:
                pts = 20
                detail = f"Partial title match in {best_match.source.title()} ({int(best_match.title_similarity * 100)}%)."
            else:
                pts = 10
                detail = f"Weak title similarity in {best_match.source.title()} ({int(best_match.title_similarity * 100)}%) — verify title accuracy."
            total_points += pts
            checks.append({
                "check": "Scholarly Registry Match",
                "passed": pts >= 20,
                "points": pts,
                "max_points": 30,
                "detail": detail,
            })

            # Author match in registry (15 pts)
            reg_authors_str = " ".join(best_match.authors)
            auth_ok = _author_matches(faculty_name, faculty_email, reg_authors_str)
            a_pts = 15 if auth_ok else 0
            total_points += a_pts
            checks.append({
                "check": "Registry Author Verification",
                "passed": auth_ok,
                "points": a_pts,
                "max_points": 15,
                "detail": (
                    f"Faculty name matched in official author list ({', '.join(best_match.authors[:4])})."
                    if auth_ok
                    else f"Faculty name '{faculty_name}' not found in registry authors ({', '.join(best_match.authors[:4]) or 'none listed'})."
                ),
            })

            # Venue / ISSN / Year consistency (10 pts)
            venue_ok = bool(venue_or_publisher and best_match.venue and _token_overlap(venue_or_publisher, best_match.venue) >= 0.4)
            issn_ok = bool(issn_isbn and any(re.sub(r"\W", "", issn_isbn).lower() == re.sub(r"\W", "", x).lower() for x in best_match.issn))
            ay_years = [int(y) for y in _YEAR_RE.findall(academic_year or "")]
            year_ok = bool(best_match.year and (not ay_years or min(ay_years) - 1 <= best_match.year <= max(ay_years) + 1))
            v_pts = 10 if (venue_ok or issn_ok) else (6 if year_ok else 0)
            total_points += v_pts
            checks.append({
                "check": "Venue / Identifier / Year Consistency",
                "passed": v_pts >= 6,
                "points": v_pts,
                "max_points": 10,
                "detail": (
                    f"Matched venue '{best_match.venue or best_match.publisher}' (Year: {best_match.year or 'N/A'})."
                    if v_pts > 0
                    else f"Entered venue/year did not clearly match registry ('{best_match.venue}', {best_match.year or 'N/A'})."
                ),
            })
        else:
            err_note = f" ({'; '.join(registry_errors)})" if registry_errors else ""
            checks.append({
                "check": "Scholarly Registry Match",
                "passed": False,
                "points": 0,
                "max_points": 55,
                "detail": f"No verified record found in Crossref or OpenAlex for this title/DOI{err_note}.",
            })

        # --- B. Uploaded Attachment Checks (max 45 pts) ---
        if att["state"] == "ok_text":
            total_points += 10
            checks.append({
                "check": "Proof Attachment Integrity",
                "passed": True,
                "points": 10,
                "max_points": 10,
                "detail": att["detail"],
            })

            t_ov = _token_overlap(title, att_text)
            t_pts = 15 if t_ov >= 0.60 else (8 if t_ov >= 0.35 else 0)
            total_points += t_pts
            checks.append({
                "check": "Attachment Title Cross-Check",
                "passed": t_pts >= 8,
                "points": t_pts,
                "max_points": 15,
                "detail": (
                    f"Entered title matched uploaded proof text ({int(t_ov * 100)}% keyword overlap)."
                    if t_pts > 0
                    else "Entered title was not clearly found inside the uploaded proof text."
                ),
            })

            att_auth_ok = _author_matches(faculty_name, faculty_email, att_text)
            aa_pts = 10 if att_auth_ok else 0
            total_points += aa_pts
            checks.append({
                "check": "Attachment Author Cross-Check",
                "passed": att_auth_ok,
                "points": aa_pts,
                "max_points": 10,
                "detail": (
                    f"Faculty name ('{faculty_name}') confirmed inside the uploaded proof document."
                    if att_auth_ok
                    else f"Faculty name ('{faculty_name}') not detected in uploaded proof text."
                ),
            })

            meta_hit = bool(
                (doi and doi.lower() in att_text.lower())
                or (issn_isbn and re.sub(r"\W", "", issn_isbn).lower() in re.sub(r"\W", "", att_text).lower())
                or (venue_or_publisher and _token_overlap(venue_or_publisher, att_text) >= 0.4)
            )
            m_pts = 10 if meta_hit else 0
            total_points += m_pts
            checks.append({
                "check": "Attachment Venue / DOI / ISSN Match",
                "passed": meta_hit,
                "points": m_pts,
                "max_points": 10,
                "detail": (
                    "DOI, ISSN/ISBN, or venue name confirmed inside the uploaded proof document."
                    if meta_hit
                    else "DOI, ISSN/ISBN, or journal/publisher name not found in uploaded proof text."
                ),
            })
        elif att["state"] in ("ok_image", "ok_binary", "remote_only"):
            total_points += 15
            checks.append({
                "check": "Proof Attachment Present (Manual Visual Check)",
                "passed": True,
                "points": 15,
                "max_points": 45,
                "detail": att["detail"],
            })
        else:
            checks.append({
                "check": "Proof Attachment Present",
                "passed": False,
                "points": 0,
                "max_points": 45,
                "detail": att["detail"],
            })
    else:
        # --- Non-Scholarly Entries (Patents, Grants/Projects, Awards, Dynamic Rows, Standalone Docs) ---
        if att["state"] == "ok_text":
            total_points += 25
            checks.append({
                "check": "Proof Attachment Integrity",
                "passed": True,
                "points": 25,
                "max_points": 25,
                "detail": att["detail"],
            })

            t_ov = _token_overlap(title, att_text)
            t_pts = 30 if t_ov >= 0.55 else (18 if t_ov >= 0.30 else 0)
            total_points += t_pts
            checks.append({
                "check": "Attachment Content vs. Entered Title",
                "passed": t_pts >= 18,
                "points": t_pts,
                "max_points": 30,
                "detail": (
                    f"Entered entry matches uploaded proof text ({int(t_ov * 100)}% keyword overlap)."
                    if t_pts > 0
                    else "Entered title/details did not clearly match text inside uploaded proof."
                ),
            })

            att_auth_ok = _author_matches(faculty_name, faculty_email, att_text)
            aa_pts = 20 if att_auth_ok else 0
            total_points += aa_pts
            checks.append({
                "check": "Faculty Name in Attachment",
                "passed": att_auth_ok,
                "points": aa_pts,
                "max_points": 20,
                "detail": (
                    f"Faculty name ('{faculty_name}') confirmed inside the uploaded proof."
                    if att_auth_ok
                    else f"Faculty name ('{faculty_name}') not found in uploaded proof text."
                ),
            })

            id_hit = bool(
                (identifier and identifier.strip().lower() in att_text.lower())
                or (venue_or_publisher and _token_overlap(venue_or_publisher, att_text) >= 0.4)
            )
            i_pts = 25 if id_hit else (10 if (not identifier and not venue_or_publisher) else 0)
            total_points += i_pts
            checks.append({
                "check": "Identifier / Organization / Agency Match",
                "passed": i_pts >= 10,
                "points": i_pts,
                "max_points": 25,
                "detail": (
                    "Patent/grant ID or issuing agency confirmed inside proof document."
                    if id_hit
                    else (
                        "No separate agency/file number entered; base document verified."
                        if i_pts > 0
                        else "Entered agency or file/reference number not found in proof text."
                    )
                ),
            })
        elif att["state"] in ("ok_image", "ok_binary", "remote_only"):
            total_points += 45
            checks.append({
                "check": "Proof Attachment Present (Manual Visual Check)",
                "passed": True,
                "points": 45,
                "max_points": 100,
                "detail": att["detail"],
            })
        else:
            checks.append({
                "check": "Proof Attachment Present",
                "passed": False,
                "points": 0,
                "max_points": 100,
                "detail": att["detail"],
            })

    confidence = max(0, min(100, int(round(total_points))))
    if confidence >= 75:
        status = "verified"
    elif confidence >= 45:
        status = "partial_match"
    else:
        status = "unverified"

    if sources_matched:
        registry_source = "+".join(sources_matched)
    elif att["state"] in ("ok_text", "ok_image", "ok_binary"):
        registry_source = "attachment_only"
    else:
        registry_source = "none"

    registry_match_dict = None
    if best_match is not None:
        registry_match_dict = {
            "source": best_match.source,
            "title": best_match.title,
            "authors": best_match.authors,
            "venue": best_match.venue,
            "year": best_match.year,
            "doi": best_match.doi,
            "issn": best_match.issn,
            "publisher": best_match.publisher,
            "url": best_match.url,
            "title_similarity": best_match.title_similarity,
            "exact_doi": best_match.exact_doi,
        }

    return {
        "status": status,
        "confidence_score": confidence,
        "checks": checks,
        "registry_source": registry_source,
        "registry_match": registry_match_dict,
        "detected_doi": doi,
    }
