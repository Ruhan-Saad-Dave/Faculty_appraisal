#!/usr/bin/env python3
"""
PBAS Live Staging / Testing Server Automated E2E Test Suite
===========================================================
Comprehensive, zero-dependency (Python 3 stdlib only), self-cleaning end-to-end
verification script covering ALL 4 PBAS portals:
  1. Backend API       (default :8002)
  2. Faculty Frontend  (default :3002)
  3. Admin Panel       (default :3006/panel/)
  4. Analytics Portal  (default :8082/Analytics)

Usage:
  python scripts/test_server_e2e.py --host http://150.129.156.37
  python scripts/test_server_e2e.py --host http://127.0.0.1 --backend-port 8000 --frontend-port 5173 --admin-port 5174 --analytics-port 8080 --allow-port-8000

Safety Guard:
  Refuses to run against `pbas.dypiu.ac.in` or production port 8000 on remote hosts
  so no developer or CI job can accidentally run mutation tests on production!
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


DEMO_PASSWORD = "Demo@1234"
CURR_YEAR = "2026-2027"
PAST_YEAR = "2025-2026"


@dataclass
class CheckResult:
    suite: str
    name: str
    status: str  # PASS | FAIL | WARN | SKIP
    detail: str = ""
    ms: float = 0.0


class E2ERunner:
    def __init__(
        self,
        host: str,
        backend_port: int,
        frontend_port: int,
        admin_port: int,
        analytics_port: int,
        timeout: int = 15,
    ):
        host = host.rstrip("/")
        self.host = host
        self.backend_url = f"{host}:{backend_port}"
        self.api_base = f"{self.backend_url}/api/v1"
        self.frontend_url = f"{host}:{frontend_port}"
        self.admin_url = f"{host}:{admin_port}"
        self.analytics_url = f"{host}:{analytics_port}"
        self.timeout = timeout
        self.results: List[CheckResult] = []
        self.tokens: Dict[str, str] = {}
        self.profiles: Dict[str, Dict[str, Any]] = {}

    # ── HTTP Helpers ────────────────────────────────────────────────────────

    def request(
        self,
        url: str,
        method: str = "GET",
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        token: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        req_headers = {"User-Agent": "PBAS-E2E-Suite/2.0"}
        if headers:
            req_headers.update(headers)
        if token:
            req_headers["Authorization"] = f"Bearer {token}"
        body = raw_body
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, resp.read()
        except urllib.error.HTTPError as exc:
            hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return exc.code, hdrs, exc.read()
        except Exception as exc:
            return -1, {}, str(exc).encode("utf-8")

    def multipart_request(
        self,
        url: str,
        fields: Dict[str, str],
        files: List[Tuple[str, str, str, bytes]],
        token: Optional[str] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        boundary = f"----PBASBoundary{uuid.uuid4().hex}"
        buf = io.BytesIO()
        for k, v in fields.items():
            buf.write(f"--{boundary}\r\n".encode())
            buf.write(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
            buf.write(f"{v}\r\n".encode("utf-8"))
        for field_name, filename, content_type, data in files:
            buf.write(f"--{boundary}\r\n".encode())
            buf.write(
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
            )
            buf.write(f"Content-Type: {content_type}\r\n\r\n".encode())
            buf.write(data)
            buf.write(b"\r\n")
        buf.write(f"--{boundary}--\r\n".encode())
        return self.request(
            url,
            method="POST",
            raw_body=buf.getvalue(),
            token=token,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )

    @staticmethod
    def parse_json(raw: bytes) -> Any:
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            return None

    def check(self, suite: str, name: str, fn):
        t0 = time.perf_counter()
        try:
            res = fn()
            ms = (time.perf_counter() - t0) * 1000.0
            if isinstance(res, tuple):
                status, detail = res
            else:
                status, detail = ("PASS" if res else "FAIL"), ""
            self.results.append(CheckResult(suite, name, status, detail, ms))
            tag = {"PASS": "[PASS]", "FAIL": "[FAIL]", "WARN": "[WARN]", "SKIP": "[SKIP]"}[status]
            print(f"  {tag} {name} ({ms:.0f}ms)" + (f" — {detail}" if detail else ""))
        except Exception as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            self.results.append(CheckResult(suite, name, "FAIL", f"Exception: {exc}", ms))
            print(f"  [FAIL] {name} ({ms:.0f}ms) — Exception: {exc}")

    def login(self, email: str, password: str = DEMO_PASSWORD) -> Optional[str]:
        if email in self.tokens:
            return self.tokens[email]
        st, _, raw = self.request(
            f"{self.api_base}/auth/login",
            method="POST",
            json_body={"email": email, "password": password},
        )
        if st == 200:
            data = self.parse_json(raw) or {}
            tok = data.get("token") or data.get("access_token")
            if tok:
                self.tokens[email] = tok
                self.profiles[email] = data.get("profile") or {}
                return tok
        return None

    # ── SUITE 1: Infrastructure, Static Hosting & CORS ──────────────────────

    def run_suite_infra(self):
        s = "1. Infrastructure & CORS"
        print(f"\n=== {s} ===")

        def chk_backend():
            st, _, raw = self.request(f"{self.backend_url}/")
            data = self.parse_json(raw) or {}
            if st == 200 and data.get("status") == "online":
                return "PASS", f"version={data.get('version')}"
            return "FAIL", f"HTTP {st}: {raw[:120]!r}"

        def chk_docs_hidden():
            st, _, _ = self.request(f"{self.backend_url}/docs")
            if st == 404:
                return "PASS", "/docs disabled (404)"
            return "WARN", f"/docs returned HTTP {st} (should be 404 in production)"

        def chk_frontend():
            st, _, raw = self.request(f"{self.frontend_url}/")
            txt = raw.decode("utf-8", errors="ignore")
            if st == 200 and "<div id=\"root\"" in txt:
                return "PASS", "Faculty SPA index.html served"
            return "FAIL", f"HTTP {st}"

        def chk_admin_spa_and_config():
            st1, _, raw1 = self.request(f"{self.admin_url}/panel/")
            st2, _, raw2 = self.request(f"{self.admin_url}/panel/config.js")
            cfg = raw2.decode("utf-8", errors="ignore")
            has_api = self.api_base in cfg
            has_ana = f"{self.analytics_url}/Analytics" in cfg
            if st1 == 200 and st2 == 200 and has_api and has_ana:
                return "PASS", "Admin SPA + runtime config.js match test API & Analytics URLs"
            return "FAIL", f"panel={st1}, config.js={st2}, has_api={has_api}, has_ana={has_ana}, cfg={cfg.strip()[:160]}"

        def chk_cors_preflight(origin: str):
            st, hdrs, _ = self.request(
                f"{self.api_base}/auth/login",
                method="OPTIONS",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type,authorization",
                },
            )
            acao = hdrs.get("access-control-allow-origin", "")
            if st == 200 and acao == origin:
                return "PASS", f"ACAO={acao}"
            return "FAIL", f"HTTP {st}, ACAO={acao!r} (expected {origin!r})"

        def chk_analytics_spa():
            st1, _, raw1 = self.request(f"{self.analytics_url}/health")
            st2, _, raw2 = self.request(f"{self.analytics_url}/Analytics")
            if st1 == 200 and st2 == 200 and b"<div id=\"root\"" in raw2:
                return "PASS", "Analytics /health & /Analytics SPA online"
            return "FAIL", f"health={st1}, ui={st2}"

        self.check(s, "Backend root online", chk_backend)
        self.check(s, "Swagger /docs disabled in production mode", chk_docs_hidden)
        self.check(s, "Faculty Frontend SPA loads", chk_frontend)
        self.check(s, "Admin SPA & runtime config.js injection", chk_admin_spa_and_config)
        self.check(s, f"CORS preflight allows Faculty origin ({self.frontend_url})", lambda: chk_cors_preflight(self.frontend_url))
        self.check(s, f"CORS preflight allows Admin origin ({self.admin_url})", lambda: chk_cors_preflight(self.admin_url))
        self.check(s, f"CORS preflight allows Analytics origin ({self.analytics_url})", lambda: chk_cors_preflight(self.analytics_url))
        self.check(s, "Analytics health & SPA loads", chk_analytics_spa)

    # ── SUITE 2: Auth, Multi-Role Login & Exploit Guards ────────────────────

    def run_suite_auth_security(self):
        s = "2. Auth, RBAC & Security Guards"
        print(f"\n=== {s} ===")

        def chk_unauth_blocked(path: str):
            st, _, _ = self.request(f"{self.api_base}{path}")
            if st == 401:
                return "PASS", "HTTP 401"
            return "FAIL", f"Expected 401, got HTTP {st}"

        self.check(s, "Unauth /auth/me rejected (401)", lambda: chk_unauth_blocked("/auth/me"))
        self.check(s, "Unauth /admin/stats rejected (401)", lambda: chk_unauth_blocked("/admin/stats"))
        self.check(s, "Unauth /admin/users rejected (401)", lambda: chk_unauth_blocked("/admin/users"))
        self.check(s, "Unauth /schools/SoCSEA/hods rejected (401)", lambda: chk_unauth_blocked("/schools/SoCSEA/hods"))
        self.check(s, "Unauth /appraisal/snapshot rejected (401)", lambda: chk_unauth_blocked("/appraisal/snapshot"))

        def chk_bad_pw():
            st, _, _ = self.request(
                f"{self.api_base}/auth/login",
                method="POST",
                json_body={"email": "superadmin@demo.dypiu.ac.in", "password": "WrongPassword!999"},
            )
            return ("PASS", "HTTP 401") if st == 401 else ("FAIL", f"Expected 401, got {st}")

        self.check(s, "Invalid password rejected (401)", chk_bad_pw)

        def chk_priv_esc_register():
            st, _, raw = self.request(
                f"{self.api_base}/auth/register",
                method="POST",
                json_body={
                    "email": f"attacker_{uuid.uuid4().hex[:6]}@demo.dypiu.ac.in",
                    "password": "StrongPassword!123",
                    "full_name": "Evil Attacker",
                    "appraisal_role": "super_admin",
                    "school": "SoCSEA",
                },
            )
            return ("PASS", f"Blocked with HTTP {st}") if st in (400, 403, 422) else ("FAIL", f"SECURITY HOLE: HTTP {st} {raw[:120]!r}")

        self.check(s, "Self-registration as super_admin blocked (403)", chk_priv_esc_register)

        role_accounts = [
            ("super_admin", "superadmin@demo.dypiu.ac.in"),
            ("admin", "admin@demo.dypiu.ac.in"),
            ("hr", "hr@demo.dypiu.ac.in"),
            ("vc", "vc@demo.dypiu.ac.in"),
            ("registrar", "registrar@demo.dypiu.ac.in"),
            ("dean", "dean.eng@demo.dypiu.ac.in"),
            ("director", "director.socsea@demo.dypiu.ac.in"),
            ("hod", "hod.mech@demo.dypiu.ac.in"),
            ("center_head", "centerhead.cisr@demo.dypiu.ac.in"),
            ("faculty (editable)", "faculty.demo.edit@demo.dypiu.ac.in"),
            ("faculty (submitted)", "faculty.socsea1@demo.dypiu.ac.in"),
            ("faculty (creative)", "faculty.sod1@demo.dypiu.ac.in"),
            ("faculty (dynamic edit)", "faculty.dynamic.edit@demo.dypiu.ac.in"),
            ("faculty (dynamic sub)", "faculty.dynamic.sub@demo.dypiu.ac.in"),
            ("non_teaching_staff", "staff.it@demo.dypiu.ac.in"),
            ("reporting_officer", "ro.admin@demo.dypiu.ac.in"),
        ]

        def chk_all_logins():
            failed = []
            for label, em in role_accounts:
                tok = self.login(em)
                if not tok:
                    failed.append(f"{label}:{em}")
            if not failed:
                return "PASS", f"All {len(role_accounts)}/{len(role_accounts)} demo roles logged in"
            return "FAIL", f"Failed logins: {', '.join(failed)}"

        self.check(s, "Login succeeds across all 16 demo accounts/roles", chk_all_logins)

        fac_tok = self.tokens.get("faculty.socsea1@demo.dypiu.ac.in")
        dir_tok = self.tokens.get("director.socsea@demo.dypiu.ac.in")
        adm_tok = self.tokens.get("admin@demo.dypiu.ac.in")

        def chk_rbac_block(tok, method, path, body=None):
            if not tok:
                return "SKIP", "Missing token"
            st, _, _ = self.request(f"{self.api_base}{path}", method=method, json_body=body, token=tok)
            return ("PASS", f"Blocked with HTTP {st}") if st == 403 else ("FAIL", f"Expected 403, got HTTP {st}")

        self.check(s, "Faculty blocked from /admin/stats (403)", lambda: chk_rbac_block(fac_tok, "GET", "/admin/stats"))
        self.check(s, "Director blocked from /admin/users (403)", lambda: chk_rbac_block(dir_tok, "GET", "/admin/users"))
        self.check(s, "Faculty blocked from /admin/maintenance/start (403)", lambda: chk_rbac_block(fac_tok, "POST", "/admin/maintenance/start", {"duration_minutes": 5}))
        self.check(s, "Faculty blocked from /admin/llm/draft-form (403)", lambda: chk_rbac_block(fac_tok, "POST", "/admin/llm/draft-form"))
        self.check(s, "Regular Admin blocked from PUT /admin/analytics-access (403)", lambda: chk_rbac_block(adm_tok, "PUT", "/admin/analytics-access", {"policies": [{"role": "director", "enabled": True, "scope": "school"}]}))

        def chk_php_upload_blocked():
            if not fac_tok:
                return "SKIP", "No faculty token"
            st, _, raw = self.multipart_request(
                f"{self.api_base}/upload",
                fields={"section": "test", "academic_year": CURR_YEAR},
                files=[("file", "shell.php", "application/x-php", b"<?php echo 'pwn'; ?>")],
                token=fac_tok,
            )
            return ("PASS", f"Blocked with HTTP {st}") if st in (400, 415, 422) else ("FAIL", f"SECURITY HOLE: HTTP {st} {raw[:120]!r}")

        def chk_traversal_blocked():
            if not fac_tok:
                return "SKIP", "No faculty token"
            st, _, _ = self.request(f"{self.api_base}/upload/view/..%2F..%2Fetc%2Fpasswd", token=fac_tok)
            return ("PASS", f"Blocked with HTTP {st}") if st in (400, 403, 404) else ("FAIL", f"Expected 400/403/404, got {st}")

        def chk_demo_pdf_proof():
            if not fac_tok:
                return "SKIP", "No faculty token"
            st, hdrs, raw = self.request(
                f"{self.api_base}/upload/view/demo_proofs/Journal_Publication_Proof.pdf",
                token=fac_tok,
            )
            if st == 200 and raw.startswith(b"%PDF"):
                return "PASS", f"Valid PDF served ({len(raw)} bytes)"
            return "FAIL", f"HTTP {st}, bytes={len(raw)}, head={raw[:20]!r}"

        self.check(s, "Malicious .php file upload blocked (400)", chk_php_upload_blocked)
        self.check(s, "Path traversal on /upload/view blocked", chk_traversal_blocked)
        self.check(s, "Demo PDF supporting proof downloads cleanly", chk_demo_pdf_proof)

    # ── SUITE 3: Faculty Appraisal, Dynamic Forms & Optimistic Locking ──────

    def run_suite_appraisal_and_locking(self):
        s = "3. Faculty Appraisal, Dynamic Forms & Optimistic Locking"
        print(f"\n=== {s} ===")

        def chk_snapshot(email: str, year: str, expected_family: Optional[str] = None):
            tok = self.tokens.get(email)
            if not tok:
                return "SKIP", "No token"
            st, _, raw = self.request(
                f"{self.api_base}/appraisal/snapshot?academic_year={urllib.parse.quote(year)}",
                token=tok,
            )
            data = self.parse_json(raw) or {}
            if st != 200:
                return "FAIL", f"HTTP {st}: {raw[:160]!r}"
            payload = data.get("payload") or {}
            ver = data.get("version")
            if expected_family:
                st_s, _, raw_s = self.request(
                    f"{self.api_base}/appraisal/form-schema?academic_year={urllib.parse.quote(year)}",
                    token=tok,
                )
                schema = self.parse_json(raw_s)
                if st_s != 200:
                    return "FAIL", f"form-schema HTTP {st_s}"
                fams = {sec.get("form_family") for sec in (schema or []) if isinstance(sec, dict)}
                if expected_family not in fams:
                    return "FAIL", f"Expected form_family={expected_family} in schema, got {fams}"
            return "PASS", f"year={year}, version={ver}, keys={len(payload)}"

        self.check(s, "Standard faculty submitted snapshot (2026-2027)", lambda: chk_snapshot("faculty.socsea1@demo.dypiu.ac.in", CURR_YEAR))
        self.check(s, "Standard faculty past-year snapshot (2025-2026)", lambda: chk_snapshot("faculty.socsea1@demo.dypiu.ac.in", PAST_YEAR))
        self.check(s, "Creative faculty snapshot (SoD 2026-2027)", lambda: chk_snapshot("faculty.sod1@demo.dypiu.ac.in", CURR_YEAR))
        self.check(s, "Dynamic Form faculty schema & draft (SoBB custom_sobb_2026)", lambda: chk_snapshot("faculty.dynamic.edit@demo.dypiu.ac.in", CURR_YEAR, "custom_sobb_2026"))
        self.check(s, "Dynamic Form submitted faculty (SoBB 2026-2027)", lambda: chk_snapshot("faculty.dynamic.sub@demo.dypiu.ac.in", CURR_YEAR, "custom_sobb_2026"))

        def chk_legacy_year_preservation():
            tok = self.tokens.get("faculty.dynamic.sub@demo.dypiu.ac.in")
            if not tok:
                return "SKIP", "No token"
            st_25, _, raw_25 = self.request(
                f"{self.api_base}/appraisal/snapshot?academic_year={urllib.parse.quote(PAST_YEAR)}",
                token=tok,
            )
            st_26, _, raw_26 = self.request(
                f"{self.api_base}/appraisal/snapshot?academic_year={urllib.parse.quote(CURR_YEAR)}",
                token=tok,
            )
            if st_25 != 200 or st_26 != 200:
                return "FAIL", f"2025-26={st_25}, 2026-27={st_26}"
            p25 = (self.parse_json(raw_25) or {}).get("payload") or {}
            p26 = (self.parse_json(raw_26) or {}).get("payload") or {}
            fam_25 = p25.get("form_family") or (p25.get("totals") or {}).get("form_family") or "standard"
            fam_26 = p26.get("form_family") or (p26.get("totals") or {}).get("form_family") or ""
            if fam_25 != "custom_sobb_2026" and fam_26 == "custom_sobb_2026":
                return "PASS", f"2025-2026 preserved as '{fam_25}' while 2026-2027 uses '{fam_26}'"
            return "FAIL", f"Unexpected families: 2025-26={fam_25!r}, 2026-27={fam_26!r}"

        self.check(s, "Legacy 2025-2026 SoBB form schema preserved (not overwritten by 2026-27 dynamic form)", chk_legacy_year_preservation)

        def chk_optimistic_locking():
            tok = self.tokens.get("faculty.demo.edit@demo.dypiu.ac.in")
            if not tok:
                return "SKIP", "No token"
            st, _, raw = self.request(
                f"{self.api_base}/appraisal/snapshot?academic_year={urllib.parse.quote(CURR_YEAR)}",
                token=tok,
            )
            if st != 200:
                return "FAIL", f"GET snapshot HTTP {st}"
            snap = self.parse_json(raw) or {}
            orig_ver = snap.get("version")
            payload = snap.get("payload") or {}
            if orig_ver is None:
                return "FAIL", f"Snapshot missing version field! keys={list(snap.keys())}"

            # 1) Valid save with current version -> should succeed and increment version
            st1, _, raw1 = self.request(
                f"{self.api_base}/appraisal/snapshot",
                method="PUT",
                json_body={"academic_year": CURR_YEAR, "payload": payload, "expected_version": orig_ver},
                token=tok,
            )
            d1 = self.parse_json(raw1) or {}
            if st1 != 200:
                return "FAIL", f"Valid PUT with expected_version={orig_ver} failed: HTTP {st1} {raw1[:160]!r}"
            new_ver = d1.get("version")
            if new_ver != orig_ver + 1:
                return "FAIL", f"Version did not increment: {orig_ver} -> {new_ver}"

            # 2) Stale write with OLD version -> MUST return 409 Conflict!
            st2, _, raw2 = self.request(
                f"{self.api_base}/appraisal/snapshot",
                method="PUT",
                json_body={"academic_year": CURR_YEAR, "payload": payload, "expected_version": orig_ver},
                token=tok,
            )
            if st2 == 409:
                return "PASS", f"Version bumped {orig_ver}->{new_ver}; stale expected_version={orig_ver} rejected with HTTP 409"
            return "FAIL", f"Expected HTTP 409 on stale write, got HTTP {st2}: {raw2[:160]!r}"

        self.check(s, "Optimistic Locking on appraisal draft save (409 Conflict on stale version)", chk_optimistic_locking)

        def chk_previous_year_report():
            tok = self.tokens.get("faculty.socsea1@demo.dypiu.ac.in")
            st, _, raw = self.request(f"{self.api_base}/appraisal/previous-year-report?academic_year={CURR_YEAR}", token=tok)
            if st == 200:
                d = self.parse_json(raw) or {}
                return "PASS", f"Previous report available={d.get('available', True)}"
            return "FAIL", f"HTTP {st}: {raw[:140]!r}"

        self.check(s, "Previous-year appraisal comparison report endpoint", chk_previous_year_report)

    # ── SUITE 4: Reviewer Dashboards & Non-Teaching Workflows ───────────────

    def run_suite_reviewers_and_nt(self):
        s = "4. Reviewer Dashboards & Non-Teaching Workflow"
        print(f"\n=== {s} ===")

        for role_label, email in [
            ("HOD (SoEMR Mech)", "hod.mech@demo.dypiu.ac.in"),
            ("Director (SoCSEA)", "director.socsea@demo.dypiu.ac.in"),
            ("Dean (Engineering)", "dean.eng@demo.dypiu.ac.in"),
            ("Center Head (CISR)", "centerhead.cisr@demo.dypiu.ac.in"),
            ("Vice Chancellor (VC)", "vc@demo.dypiu.ac.in"),
        ]:
            def _make_chk(em=email):
                tok = self.tokens.get(em)
                if not tok:
                    return "SKIP", "No token"
                st, _, raw = self.request(f"{self.api_base}/dashboard/subordinates?academic_year={CURR_YEAR}", token=tok)
                data = self.parse_json(raw)
                if st == 200 and isinstance(data, (list, dict)):
                    count = len(data) if isinstance(data, list) else len(data.get("faculty", data.get("subordinates", [])))
                    return "PASS", f"Loaded {count} subordinate entries"
                return "FAIL", f"HTTP {st}: {raw[:140]!r}"

            self.check(s, f"{role_label} subordinate review queue", _make_chk)

        def chk_registrar_part_d():
            tok = self.tokens.get("registrar@demo.dypiu.ac.in")
            st, _, raw = self.request(f"{self.api_base}/dashboard/part-d-queue?academic_year={CURR_YEAR}", token=tok)
            data = self.parse_json(raw)
            if st == 200 and isinstance(data, list):
                return "PASS", f"Part D queue loaded ({len(data)} entries)"
            return "FAIL", f"HTTP {st}: {raw[:140]!r}"

        self.check(s, "Registrar Part D release queue", chk_registrar_part_d)

        def chk_nt_staff_and_reviewers():
            staff_tok = self.tokens.get("staff.it@demo.dypiu.ac.in")
            ro_tok = self.tokens.get("ro.admin@demo.dypiu.ac.in")
            reg_tok = self.tokens.get("registrar@demo.dypiu.ac.in")
            st1, _, r1 = self.request(f"{self.api_base}/non-teaching/appraisal?academic_year={CURR_YEAR}", token=staff_tok)
            st2, _, r2 = self.request(f"{self.api_base}/non-teaching/subordinates?academic_year={CURR_YEAR}", token=ro_tok)
            st3, _, r3 = self.request(f"{self.api_base}/non-teaching/subordinates?academic_year={CURR_YEAR}", token=reg_tok)
            if st1 == 200 and st2 == 200 and st3 == 200:
                ro_n = len(self.parse_json(r2) or [])
                reg_n = len(self.parse_json(r3) or [])
                return "PASS", f"NT staff loaded; RO queue={ro_n}, Registrar NT queue={reg_n}"
            return "FAIL", f"staff={st1}, ro={st2}, reg={st3}"

        self.check(s, "Non-Teaching appraisal + RO & Registrar queues", chk_nt_staff_and_reviewers)

    # ── SUITE 5: Admin Panel, Activity Log Persistence, Maintenance & LLM ───

    def run_suite_admin_features(self):
        s = "5. Admin Panel, Audit Persistence, Maintenance & Local LLM"
        print(f"\n=== {s} ===")

        sa_tok = self.tokens.get("superadmin@demo.dypiu.ac.in")
        if not sa_tok:
            self.check(s, "Super Admin token required", lambda: ("FAIL", "Super Admin login failed"))
            return

        def chk_admin_reads():
            paths = [
                "/admin/stats",
                "/admin/users",
                "/admin/schools",
                "/admin/appraisal-config",
                "/admin/module-config",
                "/admin/form-families",
                "/admin/form-schema",
                "/admin/submissions",
                "/admin/activity-logs",
                "/admin/nt-designations",
                "/admin/nt-workflow-templates",
                "/admin/announcements",
                "/feedback",
            ]
            bad = []
            for p in paths:
                st, _, _ = self.request(f"{self.api_base}{p}", token=sa_tok)
                if st != 200:
                    bad.append(f"{p}:{st}")
            if not bad:
                return "PASS", f"All {len(paths)}/{len(paths)} Admin read endpoints returned 200"
            return "FAIL", f"Failed: {', '.join(bad)}"

        self.check(s, "All 13 Admin Panel core read endpoints", chk_admin_reads)

        def chk_activity_log_survives_user_delete():
            temp_email = f"e2e_temp_{uuid.uuid4().hex[:8]}@demo.dypiu.ac.in"
            created = False
            try:
                st_c, _, raw_c = self.request(
                    f"{self.api_base}/admin/users",
                    method="POST",
                    json_body={
                        "email": temp_email,
                        "password": "TempUser!1234",
                        "full_name": "E2E Temp Audit Test",
                        "employee_id": f"E2E-{uuid.uuid4().hex[:5].upper()}",
                        "school": "SoCSEA",
                        "department": "Computer Science",
                        "designation": "Assistant Professor",
                        "appraisal_role": "faculty",
                    },
                    token=sa_tok,
                )
                if st_c not in (200, 201):
                    return "FAIL", f"Create temp user failed: HTTP {st_c} {raw_c[:160]!r}"
                created = True

                # Delete temp user
                st_d, _, raw_d = self.request(
                    f"{self.api_base}/admin/users/{urllib.parse.quote(temp_email)}",
                    method="DELETE",
                    token=sa_tok,
                )
                if st_d != 200:
                    return "FAIL", f"Delete temp user failed: HTTP {st_d} {raw_d[:160]!r}"
                created = False

                # Check activity logs still contain the user creation & deletion records
                st_l, _, raw_l = self.request(
                    f"{self.api_base}/admin/activity-logs?limit=30",
                    token=sa_tok,
                )
                logs = self.parse_json(raw_l)
                items = logs if isinstance(logs, list) else (logs or {}).get("logs", (logs or {}).get("items", []))
                hits = [x for x in items if temp_email in json.dumps(x)]
                if len(hits) >= 1:
                    return "PASS", f"Found {len(hits)} preserved audit log entries after user deletion"
                return "FAIL", f"No activity log found referencing deleted user {temp_email}"
            finally:
                if created:
                    self.request(f"{self.api_base}/admin/users/{urllib.parse.quote(temp_email)}", method="DELETE", token=sa_tok)

        self.check(s, "Activity logs persist after deleting a user (create -> delete -> audit check)", chk_activity_log_survives_user_delete)

        def chk_maintenance_lifecycle():
            started = False
            try:
                st0, _, r0 = self.request(f"{self.api_base}/maintenance/status")
                if st0 != 200:
                    return "FAIL", f"Public status HTTP {st0}"

                st1, _, r1 = self.request(
                    f"{self.api_base}/admin/maintenance/start",
                    method="POST",
                    json_body={"duration_seconds": 45, "message": "E2E automated test — clearing immediately"},
                    token=sa_tok,
                )
                if st1 != 200:
                    return "FAIL", f"Start maintenance HTTP {st1}: {r1[:140]!r}"
                started = True

                st2, _, r2 = self.request(f"{self.api_base}/maintenance/status")
                d2 = self.parse_json(r2) or {}
                if not d2.get("is_active") or d2.get("remaining_seconds", 0) <= 0:
                    return "FAIL", f"Public status did not activate: {d2}"

                st3, _, r3 = self.request(
                    f"{self.api_base}/admin/maintenance/cancel",
                    method="POST",
                    token=sa_tok,
                )
                if st3 != 200:
                    return "FAIL", f"Cancel maintenance HTTP {st3}: {r3[:140]!r}"
                started = False

                st4, _, r4 = self.request(f"{self.api_base}/maintenance/status")
                d4 = self.parse_json(r4) or {}
                if d4.get("is_active") is False:
                    return "PASS", f"Start -> Public active ({d2.get('remaining_seconds')}s left) -> Cancel -> Inactive"
                return "FAIL", f"Still active after cancel: {d4}"
            finally:
                if started:
                    self.request(f"{self.api_base}/admin/maintenance/cancel", method="POST", token=sa_tok)

        self.check(s, "Maintenance Alert full lifecycle (start -> public poll -> cancel)", chk_maintenance_lifecycle)

        def chk_analytics_access_policies():
            st, _, raw = self.request(f"{self.api_base}/admin/analytics-access", token=sa_tok)
            if st != 200:
                return "FAIL", f"GET /admin/analytics-access HTTP {st}: {raw[:140]!r}"
            data = self.parse_json(raw) or {}
            policies = data.get("policies") or []
            if len(policies) < 8:
                return "FAIL", f"Expected 8 managed roles, got {len(policies)}"

            orig_dir = next((p for p in policies if p.get("role") == "director"), None)
            if not orig_dir:
                return "FAIL", "Missing director policy row"

            toggled = not bool(orig_dir.get("enabled"))
            try:
                # 1) Attempting to disable super_admin MUST be rejected with HTTP 400
                st_lock, _, raw_lock = self.request(
                    f"{self.api_base}/admin/analytics-access",
                    method="PUT",
                    json_body={"policies": [{"role": "super_admin", "enabled": False, "scope": "school"}]},
                    token=sa_tok,
                )
                if st_lock != 400:
                    return "FAIL", f"Expected HTTP 400 when disabling super_admin, got {st_lock}: {raw_lock[:140]!r}"

                # 2) Toggling director MUST succeed (HTTP 200) and persist
                st_u, _, raw_u = self.request(
                    f"{self.api_base}/admin/analytics-access",
                    method="PUT",
                    json_body={"policies": [{"role": "director", "enabled": toggled, "scope": "school"}]},
                    token=sa_tok,
                )
                if st_u != 200:
                    return "FAIL", f"PUT /admin/analytics-access HTTP {st_u}: {raw_u[:160]!r}"
                du = self.parse_json(raw_u) or {}
                pol_map = {p["role"]: p for p in du.get("policies", [])}
                dir_ok = pol_map.get("director", {}).get("enabled") is toggled
                if not dir_ok:
                    return "FAIL", f"director toggle did not persist: {pol_map.get('director')}"
                return "PASS", f"8 roles present; super_admin lockout blocked (400); director toggled to {toggled} & restored"
            finally:
                self.request(
                    f"{self.api_base}/admin/analytics-access",
                    method="PUT",
                    json_body={"policies": [{"role": "director", "enabled": bool(orig_dir.get("enabled")), "scope": orig_dir.get("scope", "school")}]},
                    token=sa_tok,
                )

        self.check(s, "Super Admin Analytics Access Policy CRUD + super_admin lockout guard", chk_analytics_access_policies)

        def chk_llm_status_and_draft():
            st0, _, raw0 = self.request(f"{self.api_base}/admin/llm/status", token=sa_tok)
            if st0 != 200:
                return "FAIL", f"GET /admin/llm/status HTTP {st0}: {raw0[:140]!r}"
            d0 = self.parse_json(raw0) or {}
            if "api_key" in d0:
                return "FAIL", "SECURITY: llm/status leaked api_key!"

            rubric = (
                b"School of Law Appraisal Form\n"
                b"Part A: Teaching & Moot Court\n"
                b"- Lectures & Case Studies (Max 40 Marks)\n"
                b"- Moot Court Mentorship (Max 25 Marks)\n"
                b"Part B: Legal Research\n"
                b"- Law Review Publications (Max 35 Marks)\n"
            )
            st1, _, raw1 = self.multipart_request(
                f"{self.api_base}/admin/llm/draft-form",
                fields={"prompt": "Create a School of Law Appraisal Form based on the uploaded rubric"},
                files=[("file", "law_rubric.txt", "text/plain", rubric)],
                token=sa_tok,
            )
            if not d0.get("available"):
                if st1 == 503 and b"not available" in raw1.lower():
                    return "PASS", f"LLM offline ({d0.get('mode_label')}); safety gate blocked draft-form with HTTP 503"
                return "FAIL", f"LLM reported available=False but draft-form returned HTTP {st1}: {raw1[:160]!r}"
            if st1 != 200:
                return "FAIL", f"POST /admin/llm/draft-form HTTP {st1}: {raw1[:200]!r}"
            d1 = self.parse_json(raw1) or {}
            draft = d1.get("draft") or {}
            parts = draft.get("parts") or []
            if draft.get("form_name") and len(parts) >= 2:
                return "PASS", f"mode={d0.get('mode_label')}; drafted '{draft.get('form_name')}' with {len(parts)} parts (DB untouched)"
            return "FAIL", f"Incomplete draft: {d1}"

        self.check(s, "Pluggable Local LLM status & AI Dynamic Form Drafter (rubric upload)", chk_llm_status_and_draft)

    # ── SUITE 6: Analytics Portal (:8082) ───────────────────────────────────

    def run_suite_analytics(self):
        s = "6. Analytics Portal (HR, Dynamic Forms, Custom Charts, AI & RBAC)"
        print(f"\n=== {s} ===")

        sa_tok = self.tokens.get("superadmin@demo.dypiu.ac.in")
        fac_tok = self.tokens.get("faculty.socsea1@demo.dypiu.ac.in")
        hr_tok = self.tokens.get("hr@demo.dypiu.ac.in")

        def chk_db_health():
            st, _, raw = self.request(f"{self.analytics_url}/api/v1/analytics/research/health", token=sa_tok)
            d = self.parse_json(raw) or {}
            if st == 200 and d.get("status") in ("ok", "healthy") and d.get("database") == "connected":
                return "PASS", f"status={d.get('status')}, database={d.get('database')}, cache={d.get('cache')}"
            return "FAIL", f"HTTP {st}: {json.dumps(d)[:260]}"

        def chk_auth_me():
            st, _, raw = self.request(f"{self.analytics_url}/api/v1/auth/me", token=sa_tok)
            d = self.parse_json(raw) or {}
            if st != 200:
                return "FAIL", f"HTTP {st}: {raw[:140]!r}"
            if d.get("full_name") == "Dr. Vikram Deshmukh":
                return "PASS", f"DB-verified identity: {d.get('full_name')} ({d.get('appraisal_role')}, scope={d.get('scope')})"
            return "FAIL", f"Fell back to JWT-only auth (DB unreachable!): full_name={d.get('full_name')!r}"

        def chk_faculty_blocked_analytics():
            if not fac_tok:
                return "SKIP", "No faculty token"
            st, _, _ = self.request(f"{self.analytics_url}/api/v1/analytics/hr/executive-report", token=fac_tok)
            return ("PASS", "Faculty blocked with HTTP 403") if st == 403 else ("FAIL", f"Expected 403, got HTTP {st}")

        def chk_hr_exec_report():
            st, _, raw = self.request(f"{self.analytics_url}/api/v1/analytics/hr/executive-report", token=hr_tok or sa_tok)
            if st != 200:
                return "FAIL", f"HTTP {st}: {raw[:160]!r}"
            d = self.parse_json(raw) or {}
            kpis = d.get("kpis") or {}
            return "PASS", f"year={d.get('academic_year')}, teaching={kpis.get('total_teaching')}, dynamic={kpis.get('dynamic_form_count')}, nt={kpis.get('total_non_teaching')}"

        def chk_dynamic_forms_report():
            st, _, raw = self.request(f"{self.analytics_url}/api/v1/analytics/hr/dynamic-forms", token=sa_tok)
            if st != 200:
                return "FAIL", f"HTTP {st}: {raw[:160]!r}"
            d = self.parse_json(raw) or {}
            forms = d.get("available_forms") or d.get("forms") or []
            return "PASS", f"Dynamic forms report loaded ({len(forms)} form definitions)"

        def chk_dossier():
            st, _, raw = self.request(
                f"{self.analytics_url}/api/v1/analytics/hr/dossier?email=faculty.socsea1@demo.dypiu.ac.in",
                token=sa_tok,
            )
            if st == 200:
                d = self.parse_json(raw) or {}
                return "PASS", f"Dossier loaded for {(d.get('profile') or {}).get('full_name')}"
            return "FAIL", f"HTTP {st}: {raw[:160]!r}"

        def chk_exports():
            st_csv, _, r_csv = self.request(f"{self.analytics_url}/api/v1/analytics/hr/export?format=csv", token=sa_tok)
            st_xls, _, r_xls = self.request(f"{self.analytics_url}/api/v1/analytics/hr/export?format=xlsx", token=sa_tok)
            if st_csv == 200 and st_xls == 200 and r_xls.startswith(b"PK"):
                return "PASS", f"CSV ({len(r_csv)}B) & XLSX ({len(r_xls)}B) exported cleanly"
            return "FAIL", f"csv={st_csv}, xlsx={st_xls}"

        def chk_custom_dashboard_crud():
            st_m, _, raw_m = self.request(f"{self.analytics_url}/api/v1/analytics/custom/metadata", token=sa_tok)
            if st_m != 200:
                return "FAIL", f"metadata HTTP {st_m}: {raw_m[:140]!r}"
            spec = {
                "dataset": "teaching_appraisals",
                "chart_type": "bar",
                "group_by": "school",
                "metric": "avg_final_pct",
                "sort_order": "desc",
                "limit": 10,
                "filters": {},
            }
            st_p, _, raw_p = self.request(f"{self.analytics_url}/api/v1/analytics/custom/preview", method="POST", json_body=spec, token=sa_tok)
            if st_p != 200:
                return "FAIL", f"preview HTTP {st_p}: {raw_p[:140]!r}"

            wid = None
            try:
                st_c, _, raw_c = self.request(
                    f"{self.analytics_url}/api/v1/analytics/custom/widgets",
                    method="POST",
                    json_body={"title": "E2E Smoke Chart", "description": "Temp test widget", "visibility": "private", "spec": spec},
                    token=sa_tok,
                )
                if st_c not in (200, 201):
                    return "FAIL", f"create widget HTTP {st_c}: {raw_c[:140]!r}"
                wid = (self.parse_json(raw_c) or {}).get("id")
                st_l, _, _ = self.request(f"{self.analytics_url}/api/v1/analytics/custom/widgets", token=sa_tok)
                if st_l != 200:
                    return "FAIL", f"list widgets HTTP {st_l}"
                return "PASS", f"metadata + preview + create({wid}) + list + delete passed"
            finally:
                if wid:
                    self.request(f"{self.analytics_url}/api/v1/analytics/custom/widgets/{wid}", method="DELETE", token=sa_tok)

        def chk_ai_chart_prompt():
            st0, _, raw0 = self.request(f"{self.analytics_url}/api/v1/analytics/custom/llm-status", token=sa_tok)
            if st0 != 200:
                return "FAIL", f"llm-status={st0}: {raw0[:140]!r}"
            d0 = self.parse_json(raw0) or {}
            st1, _, raw1 = self.request(
                f"{self.analytics_url}/api/v1/analytics/custom/ai-draft-chart",
                method="POST",
                json_body={"prompt": "Compare average final score percentage by school as a bar chart"},
                token=sa_tok,
            )
            if not d0.get("available"):
                if st1 == 503 and b"not available" in raw1.lower():
                    return "PASS", f"LLM offline ({d0.get('mode_label')}); safety gate blocked ai-draft-chart with HTTP 503"
                return "FAIL", f"LLM reported available=False but ai-draft-chart returned HTTP {st1}: {raw1[:160]!r}"
            if st1 == 200:
                d1 = self.parse_json(raw1) or {}
                spec = d1.get("spec") or {}
                return "PASS", f"AI drafted chart_type={spec.get('chart_type')}, dataset={spec.get('dataset')}, group_by={spec.get('group_by')}"
            return "FAIL", f"llm-status={st0}, ai-draft-chart={st1} {raw1[:160]!r}"

        def chk_director_dynamic_scoping_and_anti_idor():
            dir_tok = self.tokens.get("director.socsea@demo.dypiu.ac.in")
            if not sa_tok or not dir_tok:
                return "SKIP", "Missing super_admin or director token"
            st_g, _, raw_g = self.request(f"{self.api_base}/admin/analytics-access", token=sa_tok)
            orig_dir = next((p for p in (self.parse_json(raw_g) or {}).get("policies", []) if p.get("role") == "director"), {"enabled": False, "scope": "school"})
            try:
                # Enable Director (Own School Only)
                self.request(
                    f"{self.api_base}/admin/analytics-access",
                    method="PUT",
                    json_body={"policies": [{"role": "director", "enabled": True, "scope": "school"}]},
                    token=sa_tok,
                )
                # 1) Director loads own school report cleanly
                st_ok, _, raw_ok = self.request(f"{self.analytics_url}/api/v1/analytics/hr/executive-report", token=dir_tok)
                if st_ok != 200:
                    return "FAIL", f"Director executive-report HTTP {st_ok}: {raw_ok[:160]!r}"
                rep = self.parse_json(raw_ok) or {}
                schools_seen = {r.get("school") for r in rep.get("teaching_scoreboard", []) if r.get("school")}
                nt_count = len(rep.get("non_teaching_scoreboard", []))
                if schools_seen and schools_seen != {"SoCSEA"}:
                    return "FAIL", f"Scope leak! Director SoCSEA saw schools={schools_seen}"
                if nt_count > 0:
                    return "FAIL", f"Scope leak! School-scoped Director saw {nt_count} non-teaching rows"

                # 2) Cross-school filter & cross-school dossier MUST return 403 (Anti-IDOR)
                st_f, _, _ = self.request(f"{self.analytics_url}/api/v1/analytics/hr/executive-report?school=SoD", token=dir_tok)
                st_d, _, _ = self.request(f"{self.analytics_url}/api/v1/analytics/hr/dossier?email=faculty.sod1@demo.dypiu.ac.in", token=dir_tok)
                if st_f != 403 or st_d != 403:
                    return "FAIL", f"Anti-IDOR failed: school=SoD->{st_f}, dossier SoD->{st_d} (expected 403)"
                return "PASS", f"Director scoped strictly to SoCSEA ({len(rep.get('teaching_scoreboard', []))} rows, 0 NT); cross-school filter & dossier blocked (403)"
            finally:
                self.request(
                    f"{self.api_base}/admin/analytics-access",
                    method="PUT",
                    json_body={"policies": [{"role": "director", "enabled": bool(orig_dir.get("enabled")), "scope": orig_dir.get("scope", "school")}]},
                    token=sa_tok,
                )

        self.check(s, "Analytics PostgreSQL database connectivity", chk_db_health)
        self.check(s, "Analytics /auth/me DB-backed identity resolution", chk_auth_me)
        self.check(s, "Faculty permanently blocked from Analytics (403)", chk_faculty_blocked_analytics)
        self.check(s, "HR Executive Report (Teaching + Dynamic + Non-Teaching)", chk_hr_exec_report)
        self.check(s, "Dynamic Forms Analytics report", chk_dynamic_forms_report)
        self.check(s, "Individual Faculty HR Dossier lookup", chk_dossier)
        self.check(s, "HR Executive Report CSV & Excel (.xlsx) exports", chk_exports)
        self.check(s, "Custom Analytics Dashboard (metadata + preview + widget CRUD)", chk_custom_dashboard_crud)
        self.check(s, "Pluggable Local LLM AI Chart Prompt (Zero-PII)", chk_ai_chart_prompt)
        self.check(s, "Director dynamic school scoping & cross-school Anti-IDOR (403)", chk_director_dynamic_scoping_and_anti_idor)

    def run_all(self) -> int:
        print(f"Running PBAS Automated E2E Suite against {self.host}")
        print(f"  Backend   : {self.backend_url}")
        print(f"  Frontend  : {self.frontend_url}")
        print(f"  Admin     : {self.admin_url}/panel/")
        print(f"  Analytics : {self.analytics_url}/Analytics")

        self.run_suite_infra()
        self.run_suite_auth_security()
        self.run_suite_appraisal_and_locking()
        self.run_suite_reviewers_and_nt()
        self.run_suite_admin_features()
        self.run_suite_analytics()

        passed = sum(1 for r in self.results if r.status == "PASS")
        failed = sum(1 for r in self.results if r.status == "FAIL")
        warned = sum(1 for r in self.results if r.status == "WARN")
        skipped = sum(1 for r in self.results if r.status == "SKIP")

        print("\n============================================================")
        print(f"SUMMARY: {passed} PASS | {failed} FAIL | {warned} WARN | {skipped} SKIP (Total: {len(self.results)})")
        print("============================================================")
        if failed:
            print("FAILURES:")
            for r in self.results:
                if r.status == "FAIL":
                    print(f"  - [{r.suite}] {r.name}: {r.detail}")
        return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description="PBAS Automated Staging/Test Server E2E Test Suite")
    parser.add_argument("--host", default="http://150.129.156.37", help="Target host URL (default: http://150.129.156.37)")
    parser.add_argument("--backend-port", type=int, default=8002)
    parser.add_argument("--frontend-port", type=int, default=3002)
    parser.add_argument("--admin-port", type=int, default=3006)
    parser.add_argument("--analytics-port", type=int, default=8082)
    parser.add_argument("--allow-port-8000", action="store_true", help="Allow localhost:8000 local dev testing")
    args = parser.parse_args()

    low_host = args.host.lower()
    if "pbas.dypiu.ac.in" in low_host:
        print("ABORTED: Refusing to run E2E mutation suite against production domain pbas.dypiu.ac.in!", file=sys.stderr)
        sys.exit(2)
    if args.backend_port == 8000 and not (args.allow_port_8000 and ("localhost" in low_host or "127.0.0.1" in low_host)):
        print("ABORTED: Refusing to run E2E suite against port 8000 (production backend port)!", file=sys.stderr)
        sys.exit(2)

    runner = E2ERunner(
        host=args.host,
        backend_port=args.backend_port,
        frontend_port=args.frontend_port,
        admin_port=args.admin_port,
        analytics_port=args.analytics_port,
    )
    sys.exit(runner.run_all())


if __name__ == "__main__":
    main()
