"""Tests for PostgreSQL / Supabase database URL normalization."""

from framework.state.store import normalize_database_url


def test_normalize_supabase_pooler_url():
    url, kwargs = normalize_database_url(
        "postgres://postgres.abc:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require"
    )
    assert url.startswith("postgresql+asyncpg://postgres.abc:secret@")
    assert "sslmode=" not in url
    assert kwargs == {"ssl": "require", "statement_cache_size": 0}


def test_normalize_standard_postgres_url():
    url, kwargs = normalize_database_url("postgresql://user:pass@localhost:5432/jobscout")
    assert url == "postgresql+asyncpg://user:pass@localhost:5432/jobscout"
    assert kwargs == {}


def test_normalize_sqlite_url_unchanged():
    raw = "sqlite+aiosqlite:///./data/harness.db"
    url, kwargs = normalize_database_url(raw)
    assert url == raw
    assert kwargs == {}
