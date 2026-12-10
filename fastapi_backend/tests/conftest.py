"""Pytest configuration: use NullPool so asyncpg connections are never reused across TestClient event loops."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv

load_dotenv(BACKEND_DIR / ".env")

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import app.db.session as db_session

test_engine = create_async_engine(
    db_session.DATABASE_URL,
    poolclass=NullPool,
    echo=False,
    future=True,
)
db_session.engine = test_engine
db_session.AsyncSessionLocal.configure(bind=test_engine)
