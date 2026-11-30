"""Fixtures for the handover scenarios.

Requires DATABASE_URL and REDIS_URL to point at disposable services; each test
resets the public schema and re-seeds the deterministic demo batch.
"""
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 32)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("DATABASE_URL", "postgresql://lab@127.0.0.1:5432/lab")
os.environ.setdefault("DEMO_PASSWORD", "Local-paddle-2026!")

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def ready():
    from src.database import migrate, pool
    pool.open(wait=True)
    yield
    pool.close()


@pytest.fixture()
def seeded(ready):
    from src.database import migrate, pool
    with pool.connection() as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    migrate()
    from scripts.seed_demo import seed
    seed()
