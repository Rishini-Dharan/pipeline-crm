from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

settings = get_settings()

_database_url = settings.database_url
if _database_url.startswith("postgresql://"):
    _database_url = "postgresql+psycopg://" + _database_url.removeprefix("postgresql://")
elif _database_url.startswith("postgres://"):
    _database_url = "postgresql+psycopg://" + _database_url.removeprefix("postgres://")

_connect_args = {"check_same_thread": False} if _database_url.startswith("sqlite") else {}
engine = create_engine(_database_url, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def install_booking_guards(engine_to_use) -> None:
    """Database-level double-booking guard (the real enforcement; the router's
    overlap pre-check is only a fast-path for a friendly 409).

    Postgres: EXCLUDE USING gist over (host, tstzrange [start,end)) for booked
    rows — needs btree_gist. SQLite (dev/tests): BEFORE INSERT/UPDATE triggers
    with the same overlap predicate. Idempotent; safe to call on every boot.
    """
    dialect = engine_to_use.dialect.name
    statements: list[str] = []
    if dialect == "postgresql":
        statements = [
            "CREATE EXTENSION IF NOT EXISTS btree_gist",
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_booking_no_overlap') THEN
                    ALTER TABLE bookings ADD CONSTRAINT uq_booking_no_overlap
                    EXCLUDE USING gist (
                        host_user_id WITH =,
                        tstzrange(start_at, end_at, '[)') WITH &&
                    ) WHERE (status = 'booked');
                END IF;
            END $$
            """,
        ]
    elif dialect == "sqlite":
        overlap = (
            "SELECT 1 FROM bookings "
            "WHERE host_user_id = NEW.host_user_id AND status = 'booked' "
            "AND start_at < NEW.end_at AND end_at > NEW.start_at "
            "AND id != NEW.id"
        )
        statements = [
            f"""CREATE TRIGGER IF NOT EXISTS trg_booking_no_overlap_insert
            BEFORE INSERT ON bookings WHEN NEW.status = 'booked'
            BEGIN SELECT RAISE(ABORT, 'double_booking')
            WHERE EXISTS ({overlap}); END""",
            f"""CREATE TRIGGER IF NOT EXISTS trg_booking_no_overlap_update
            BEFORE UPDATE ON bookings WHEN NEW.status = 'booked'
            BEGIN SELECT RAISE(ABORT, 'double_booking')
            WHERE EXISTS ({overlap}); END""",
        ]
    if statements:
        with engine_to_use.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))


def init_db() -> None:
    """Dev convenience only: create tables if missing.

    Before a real deploy this must be replaced by Alembic migrations — creating
    schema on startup cannot evolve an existing database safely.
    """
    from app import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(bind=engine)
    try:
        install_booking_guards(engine)
    except Exception as e:  # never fail boot because a guard DDL hiccuped; log loudly
        print(f"[db] WARNING: could not install booking guards: {e!r}")
