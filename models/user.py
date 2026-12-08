from sqlalchemy import Column, String, DateTime
from database import Base
import datetime

ADMIN_ROLE = "admin"
"""The ``User.role`` of admins."""

class User(Base):
    __tablename__ = "user"

    id = Column(String, primary_key=True, nullable=False)  # Auth0 user ID as primary key
    username = Column(String, unique=True, index=True, nullable=False)  # Username derived from email
    first_name = Column(String, nullable=True, default='')
    last_name = Column(String, nullable=True, default='')
    email = Column(String, unique=True, index=True, nullable=False)
    picture = Column(String, nullable=True)
    role = Column(String, nullable=False, default='user')  # User role
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))
