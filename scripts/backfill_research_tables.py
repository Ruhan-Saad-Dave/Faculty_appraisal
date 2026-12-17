#!/usr/bin/env python3
"""
Safe, Idempotent Research Table Backfill from `appraisal_snapshots`
===================================================================
Historical PBAS appraisals stored Part-B research rows (journals, books, patents,
projects, proposals, conferences, awards, research guidance) inside
`appraisal_snapshots.payload -> form` JSONB before relational table shredding was
enabled. If relational Part-B tables are empty (0 rows), Research Analytics tabs
show empty charts.

This script safely extracts ONLY valid non-blank rows from `appraisal_snapshots`
into the relational Part-B tables:
  - Filters out blank placeholder rows (empty title / 'NA' / '-' / 'nil')
  - Skips any (faculty_email, academic_year) that ALREADY has rows in a target table
    so re-running is 100% idempotent and NEVER duplicates data
  - Runs in --dry-run mode by default (zero DB writes until --apply is passed!)

Usage:
  # Preview counts without writing anything:
  python scripts/backfill_research_tables.py --dry-run

  # Apply safely using DATABASE_URL from .env:
  python scripts/backfill_research_tables.py --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select, text  # noqa: E402
from src.models import part_b as mb  # noqa: E402
from src.models.core import AppraisalSnapshot  # noqa: E402
from src.setup.database import AsyncSessionLocal  # noqa: E402

NULL_LIKE = {"", "-", "--", "na", "n/a", "nil", "none", "null", "0", "not applicable"}


def _clean_str(val: Any, max_len: int = 500) -> Optional[str]:
    if val is None:
        return None
    s = re.sub(r"\s+", " ", str(val)).strip()
    return s[:max_len] if s else None


def _is_valid_text(val: Any) -> bool:
    s = (_clean_str(val) or "").lower().strip(" .,-")
    return bool(s) and s not in NULL_LIKE


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except Exception:
        return None


def _safe_date(val: Any) -> Optional[date]:
    s = _clean_str(val, 40)
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except Exception:
            continue
    return None


def _scores(item: Dict[str, Any]) -> Dict[str, Optional[float]]:
    return {
        "score": _safe_float(item.get("score")),
        "hod_score": _safe_float(item.get("hod")),
        "director_score": _safe_float(item.get("director")),
        "dean_score": _safe_float(item.get("dean")),
        "vc_score": _safe_float(item.get("vc")),
    }


async def run_backfill(apply: bool) -> None:
    counts = {
        "journal_publications": 0,
        "book_publications": 0,
        "patents": 0,
        "research_projects": 0,
        "external_research_projects": 0,
        "research_proposals": 0,
        "conferences": 0,
        "awards": 0,
        "research_guidance": 0,
    }

    async with AsyncSessionLocal() as db:
        # Check which (faculty_email, academic_year) pairs already exist per table
        existing_pairs: Dict[str, set[tuple[str, str]]] = {}
        for tbl in counts:
            res = await db.execute(text(f'SELECT DISTINCT LOWER(TRIM(faculty_email)), academic_year FROM "{tbl}"'))
            existing_pairs[tbl] = {(str(r[0] or ""), str(r[1] or "")) for r in res.fetchall()}

        snaps = (await db.execute(select(AppraisalSnapshot))).scalars().all()
        print(f"Scanning {len(snaps)} appraisal snapshots (mode={'APPLY' if apply else 'DRY-RUN'})...")

        for sn in snaps:
            em = (sn.faculty_email or "").strip().lower()
            yr = (sn.academic_year or "").strip()
            if not em or not yr:
                continue
            payload = sn.payload
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except Exception:
                    continue
            if not isinstance(payload, dict):
                continue
            form = payload.get("form") if isinstance(payload.get("form"), dict) else {}
            fam = str(payload.get("form_family") or "standard")

            # 1. Journals
            if (em, yr) not in existing_pairs["journal_publications"]:
                for idx, item in enumerate(form.get("journals") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["journal_publications"] += 1
                    if apply:
                        db.add(mb.JournalPublication(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            journal=_clean_str(item.get("journal"), 500),
                            issn=_clean_str(item.get("issn"), 100),
                            indexing=_clean_str(item.get("indexing"), 255),
                            **_scores(item),
                        ))

            # 2. Books
            if (em, yr) not in existing_pairs["book_publications"]:
                for idx, item in enumerate(form.get("books") or [], start=1):
                    if not isinstance(item, dict) or not (_is_valid_text(item.get("title")) or _is_valid_text(item.get("book"))):
                        continue
                    counts["book_publications"] += 1
                    if apply:
                        db.add(mb.BookPublication(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title") or item.get("book"), 1000),
                            book=_clean_str(item.get("book"), 500),
                            issn=_clean_str(item.get("issn"), 100),
                            isbn=_clean_str(item.get("isbn"), 100),
                            publisher=_clean_str(item.get("publisher"), 255),
                            coauthor=_clean_str(item.get("coauthor"), 255),
                            first_author=_clean_str(item.get("first_author"), 50),
                            **_scores(item),
                        ))

            # 3. Patents
            if (em, yr) not in existing_pairs["patents"]:
                for idx, item in enumerate(form.get("patents") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["patents"] += 1
                    if apply:
                        db.add(mb.Patent(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            type=_clean_str(item.get("type"), 150),
                            scope=_clean_str(item.get("scope") or item.get("type"), 150),
                            patent_date=_safe_date(item.get("patent_date") or item.get("date")),
                            patent_status=_clean_str(item.get("patent_status") or item.get("status"), 150),
                            file_no=_clean_str(item.get("file_no"), 150),
                            **_scores(item),
                        ))

            # 4. Internal Research Projects (projects2 / internalProjects)
            if (em, yr) not in existing_pairs["research_projects"]:
                items = (form.get("projects2") or []) + (form.get("internalProjects") or [])
                for idx, item in enumerate(items, start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["research_projects"] += 1
                    if apply:
                        db.add(mb.ResearchProject(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            agency=_clean_str(item.get("agency"), 255),
                            sanction_date=_safe_date(item.get("sanction_date") or item.get("date")),
                            amount=_safe_float(item.get("amount")),
                            role=_clean_str(item.get("role"), 100),
                            project_status=_clean_str(item.get("project_status") or item.get("status"), 100),
                            **_scores(item),
                        ))

            # 5. External Research Projects
            if (em, yr) not in existing_pairs["external_research_projects"]:
                for idx, item in enumerate(form.get("externalProjects") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["external_research_projects"] += 1
                    if apply:
                        db.add(mb.ExternalResearchProject(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            agency=_clean_str(item.get("agency"), 255),
                            sanction_date=_safe_date(item.get("sanction_date") or item.get("date")),
                            amount=_safe_float(item.get("amount")),
                            role=_clean_str(item.get("role"), 100),
                            project_status=_clean_str(item.get("project_status") or item.get("status"), 100),
                            **_scores(item),
                        ))

            # 6. Research Proposals
            if (em, yr) not in existing_pairs["research_proposals"]:
                for idx, item in enumerate(form.get("proposals") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["research_proposals"] += 1
                    if apply:
                        db.add(mb.ResearchProposal(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            duration=_clean_str(item.get("duration"), 100),
                            agency=_clean_str(item.get("agency"), 255),
                            amount=_safe_float(item.get("amount")),
                            **_scores(item),
                        ))

            # 7. Conferences
            if (em, yr) not in existing_pairs["conferences"]:
                for idx, item in enumerate(form.get("confs") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["conferences"] += 1
                    if apply:
                        db.add(mb.Conference(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            type=_clean_str(item.get("type"), 200),
                            organization=_clean_str(item.get("organization") or item.get("org"), 255),
                            level=_clean_str(item.get("level"), 150),
                            **_scores(item),
                        ))

            # 8. Awards
            if (em, yr) not in existing_pairs["awards"]:
                for idx, item in enumerate(form.get("awards") or [], start=1):
                    if not isinstance(item, dict) or not _is_valid_text(item.get("title")):
                        continue
                    counts["awards"] += 1
                    if apply:
                        db.add(mb.Award(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, title=_clean_str(item.get("title"), 1000),
                            award_date=_safe_date(item.get("award_date") or item.get("date")),
                            agency=_clean_str(item.get("agency"), 255),
                            level=_clean_str(item.get("level"), 150),
                            **_scores(item),
                        ))

            # 9. Research Guidance
            if (em, yr) not in existing_pairs["research_guidance"]:
                for idx, item in enumerate(form.get("research") or [], start=1):
                    if not isinstance(item, dict) or not (_is_valid_text(item.get("degree")) or _is_valid_text(item.get("student_name") or item.get("student"))):
                        continue
                    counts["research_guidance"] += 1
                    if apply:
                        db.add(mb.ResearchGuidance(
                            id=uuid.uuid4(), faculty_email=em, academic_year=yr, form_family=fam,
                            row_no=idx, degree=_clean_str(item.get("degree"), 100),
                            student_name=_clean_str(item.get("student_name") or item.get("student"), 255),
                            thesis=_clean_str(item.get("thesis") or item.get("title"), 500),
                            **_scores(item),
                        ))

        if apply:
            await db.commit()
            print("COMMITTED backfill successfully!")
        else:
            print("DRY-RUN complete (no rows written). Re-run with --apply to commit.")

        for tbl, cnt in counts.items():
            print(f"  {tbl:28s}: {cnt:4d} valid rows")


def main():
    parser = argparse.ArgumentParser(description="Safely backfill PBAS relational research tables from appraisal_snapshots")
    parser.add_argument("--apply", action="store_true", help="Commit rows to database (default is read-only dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Preview row counts without writing to DB")
    args = parser.parse_args()
    asyncio.run(run_backfill(apply=bool(args.apply and not args.dry_run)))


if __name__ == "__main__":
    main()
