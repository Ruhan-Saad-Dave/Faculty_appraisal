"""
Localhost Demo Backend Launcher for PBAS (Faculty_appraisal).

Starts FastAPI on http://localhost:8000 backed by a 100% synthetic SQLite demo DB
(with 2FA disabled and local email/password auth enabled). Requires NO PostgreSQL
or Docker installation and uses ZERO production data or credentials.

On first run (if scripts/local_demo/demo.db does not exist yet), this launcher
automatically invokes seed_demo_db.py to generate the dummy database and sample
PDF proofs before starting Uvicorn.

Usage (from the Faculty_appraisal repo root):
    python scripts/local_demo/run_backend.py
"""
import asyncio
import os
import sys
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
BACKEND_DIR = DEMO_DIR.parents[1]
DB_PATH = (DEMO_DIR / "demo.db").resolve()
UPLOADS_DIR = (DEMO_DIR / "uploads").resolve()
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

# Configure environment BEFORE importing FastAPI / SQLAlchemy
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{DB_PATH.as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["TESTING"] = "False"
os.environ["USE_LOCAL_AUTH"] = "true"
os.environ["TWO_FACTOR_AUTH"] = "false"
os.environ["MFA_ENABLED"] = "false"
os.environ["ALLOW_MOCK_USER"] = "false"
os.environ["JWT_SECRET_KEY"] = "local-demo-jwt-secret-key-not-for-production-2026"
os.environ["USE_LOCAL_STORAGE"] = "true"
os.environ["LOCAL_STORAGE_DIR"] = str(UPLOADS_DIR)
os.environ["APP_URL"] = "http://localhost:8000"
os.environ["FRONTEND_URL"] = "http://localhost:5173"
os.environ["CORS_ALLOWED_ORIGINS"] = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:5174,http://127.0.0.1:5174,"
    "http://localhost:3000,http://127.0.0.1:3000"
)
os.environ["SKIP_AUTO_MIGRATIONS"] = "true"

# Register SQLite JSONB -> TEXT compiler so PostgreSQL JSONB columns work seamlessly on SQLite
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "TEXT"


sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(DEMO_DIR))
os.chdir(str(BACKEND_DIR))


def ensure_seeded():
    if not DB_PATH.exists():
        print("[PBAS Local Demo] demo.db not found — generating fresh dummy database...")
        import seed_demo_db
        asyncio.run(seed_demo_db.seed_all())
    else:
        # Ensure any newly added ORM tables & columns exist on older demo.db files
        async def _sync_new_tables():
            from sqlalchemy import text as _text
            from src.setup.database import Base, engine
            import src.models  # noqa: F401
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                for tbl in ("appraisal_snapshots", "declarations", "form_section_definitions"):
                    cols = {r[1] for r in (await conn.execute(_text(f'PRAGMA table_info("{tbl}")'))).fetchall()}
                    if cols and "version" not in cols:
                        await conn.execute(_text(f'ALTER TABLE "{tbl}" ADD COLUMN version INTEGER NOT NULL DEFAULT 1'))
                # Seed default analytics_access_policies rows if table is empty
                cnt = (await conn.execute(_text("SELECT COUNT(*) FROM analytics_access_policies"))).scalar() or 0
                if cnt == 0:
                    for role, en, sc in (
                        ("super_admin", 1, "all"),
                        ("admin", 1, "all"),
                        ("hr", 1, "all"),
                        ("vc", 0, "all"),
                        ("registrar", 0, "all"),
                        ("dean", 0, "division"),
                        ("director", 0, "school"),
                        ("hod", 0, "department"),
                    ):
                        await conn.execute(
                            _text(
                                "INSERT OR IGNORE INTO analytics_access_policies (role, enabled, scope, updated_by) "
                                "VALUES (:r, :en, :sc, 'system_seed')"
                            ),
                            {"r": role, "en": en, "sc": sc},
                        )
        asyncio.run(_sync_new_tables())


if __name__ == "__main__":
    ensure_seeded()
    import uvicorn
    from src.main import app

    print("[PBAS Local Demo] Backend starting on http://localhost:8000 (Swagger: http://localhost:8000/docs)")
    print(f"[PBAS Local Demo] Database : {DB_PATH}")
    print(f"[PBAS Local Demo] Uploads  : {UPLOADS_DIR}")
    print("[PBAS Local Demo] Password : Demo@1234 (all synthetic demo accounts, 2FA disabled)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
