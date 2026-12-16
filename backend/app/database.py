from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import get_settings

settings = get_settings()

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from sqlalchemy import inspect, text
    from .models import db_models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    # Lightweight column migration for existing SQLite files
    inspector = inspect(engine)
    if "leads" in inspector.get_table_names():
        lead_cols = {c["name"] for c in inspector.get_columns("leads")}
        with engine.begin() as conn:
            if "human_takeover" not in lead_cols:
                conn.execute(text("ALTER TABLE leads ADD COLUMN human_takeover BOOLEAN DEFAULT 0"))
            if "assigned_ae" not in lead_cols:
                conn.execute(text("ALTER TABLE leads ADD COLUMN assigned_ae VARCHAR(120)"))
    if "messages" in inspector.get_table_names():
        msg_cols = {c["name"] for c in inspector.get_columns("messages")}
        with engine.begin() as conn:
            if "sender_label" not in msg_cols:
                conn.execute(text("ALTER TABLE messages ADD COLUMN sender_label VARCHAR(120)"))
