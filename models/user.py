from sqlalchemy import Boolean, Column, String, DateTime, true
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
    # Whether the models in this user's Battles may search the web first
    # (a Settings choice, on unless they turn it off). Each Battle copies it
    # when it starts.
    web_search = Column(Boolean, nullable=False, default=True, server_default=true())
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))
