from sqlalchemy import create_engine, event
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from dotenv import load_dotenv
import os

# Load environment variables from .env
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError("DATABASE_URL is not set in your .env file!")
# A hosted database closes connections that sit idle. pool_pre_ping tests a
# connection before handing it out and replaces a dead one, so the first
# requests after a quiet spell do not hang on it; pool_recycle retires
# connections before the server's idle limit reaches them.
_POOL = {"pool_pre_ping": True, "pool_recycle": 300}
engine = create_engine(DATABASE_URL, **({"connect_args": {"check_same_thread": False}} if DATABASE_URL.startswith("sqlite:") else _POOL))
if DATABASE_URL.startswith("sqlite:"):
    @event.listens_for(engine, "connect")
    def _sqlite_constraints(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Dependency to get DB session
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Dependency to get Redis client
def get_redis():
    """Dependency to get Redis client for caching"""
    try:
        from redis_client import redis_client
        return redis_client
    except Exception as e:
        print(f"Warning: Redis client not available: {e}")
        return None

def create_table():
    Base.metadata.create_all(bind=engine)
