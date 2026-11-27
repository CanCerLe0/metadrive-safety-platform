"""SQLite connection and transaction configuration."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


def make_engine(path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}", future=True, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    return engine


class Database:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self.engine = make_engine(self.path)
        self.session_factory = sessionmaker(self.engine, expire_on_commit=False)

    def create_schema(self) -> None:
        from alembic import command
        from alembic.config import Config

        config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
        config.attributes["database_path"] = self.path
        command.upgrade(config, "head")

    @contextmanager
    def session(self):
        with self.session_factory() as session:
            try:
                yield session
            except BaseException:
                session.rollback()
                raise

    @contextmanager
    def write_session(self):
        # Acquire the SQLite writer lock before reading a version head. This
        # makes head validation and the ensuing insert one atomic decision.
        with self.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session

