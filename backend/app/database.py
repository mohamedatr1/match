import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./match.db")
# Managed providers (Neon/Vercel Postgres) expose postgres:// or postgresql://;
# SQLAlchemy needs an explicit psycopg v3 driver.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgres://"):]
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgresql://"):]

IS_SQLITE = DATABASE_URL.startswith("sqlite")


class Base(DeclarativeBase):
    pass


if IS_SQLITE:
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 30},
                           pool_pre_ping=True)
else:
    # Pooled serverless Postgres (Neon/PgBouncer transaction pooling): disable
    # psycopg3 server-side prepared statements and keep the pool small.
    engine = create_engine(DATABASE_URL,
                           connect_args={"prepare_threshold": None, "connect_timeout": 10,
                                         "application_name": "match"},
                           pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=300)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
