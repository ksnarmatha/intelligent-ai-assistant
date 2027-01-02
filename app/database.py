import os
from collections.abc import Generator, Mapping

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

load_dotenv()


def _database_url_from_env(environ: Mapping[str, str]) -> URL:
    is_vercel = environ.get("VERCEL") == "1"
    database_url = environ.get("DATABASE_URL")
    if is_vercel and not database_url:
        raise RuntimeError("DATABASE_URL is required when VERCEL=1.")

    if database_url:
        try:
            url = make_url(database_url)
        except (ArgumentError, TypeError, ValueError):
            raise RuntimeError("DATABASE_URL must be a valid PostgreSQL URL.") from None

        if url.drivername in {"postgres", "postgresql"}:
            url = url.set(drivername="postgresql+psycopg2")
        if url.drivername != "postgresql+psycopg2":
            raise RuntimeError(
                "DATABASE_URL must use PostgreSQL with the installed psycopg2 driver."
            )
        if not url.host:
            raise RuntimeError("DATABASE_URL must include a PostgreSQL hostname.")
        if not url.database:
            raise RuntimeError("DATABASE_URL must include a PostgreSQL database name.")
        if is_vercel and url.query.get("sslmode") not in {
            "require",
            "verify-ca",
            "verify-full",
        }:
            raise RuntimeError(
                "DATABASE_URL must use sslmode=require, verify-ca, or verify-full "
                "when VERCEL=1."
            )
        return url

    required_env_vars = ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_NAME")
    missing_env_vars = [name for name in required_env_vars if not environ.get(name)]
    if missing_env_vars:
        raise RuntimeError(
            "Set DATABASE_URL or the local database variables: "
            f"{', '.join(required_env_vars)}."
        )

    try:
        port = int(environ.get("DB_PORT", "5432"))
    except ValueError:
        raise RuntimeError("DB_PORT must be an integer between 1 and 65535.") from None
    if not 1 <= port <= 65535:
        raise RuntimeError("DB_PORT must be an integer between 1 and 65535.")

    return URL.create(
        drivername="postgresql+psycopg2",
        username=environ["DB_USER"],
        password=environ["DB_PASSWORD"],
        host=environ["DB_HOST"],
        port=port,
        database=environ["DB_NAME"],
    )


def _create_engine(url: URL, environ: Mapping[str, str]):
    engine_options: dict[str, object] = {"pool_pre_ping": True}
    if environ.get("VERCEL") == "1":
        engine_options["poolclass"] = NullPool
    return create_engine(url, **engine_options)


DATABASE_URL = _database_url_from_env(os.environ)
engine = _create_engine(DATABASE_URL, os.environ)

MIGRATION_DATABASE_URL = (
    _database_url_from_env(
        {
            **os.environ,
            "DATABASE_URL": os.environ["MIGRATION_DATABASE_URL"],
        }
    )
    if os.environ.get("MIGRATION_DATABASE_URL")
    else DATABASE_URL
)

migration_engine = _create_engine(MIGRATION_DATABASE_URL, os.environ)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
